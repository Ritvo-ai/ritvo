"""Phase 2, part A: config, onboarding, the service's new rules and the approval commands."""

import json
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import make_stack
from fastapi.testclient import TestClient
from test_asks import edit, message
from test_onboarding import _config, _init, _secrets
from test_onboarding import work as work
from typer.testing import CliRunner

from ritvo.adapter_contract.bundle import new_seed
from ritvo.adapter_contract.canonical import canonical
from ritvo.adapter_contract.grant import GRANT_KEY_PATH
from ritvo.adapter_contract.signing import sign
from ritvo.cli.main import app
from ritvo.cli.onboarding import apply_config, check_config
from ritvo.config.load import ConfigError, load_config, parse_config
from ritvo.enforcement.runtime import open_secrets
from ritvo.governance_os.service.run import ServiceBuildError, build_service

runner = CliRunner()


def _yaml(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _rewrite(path: Path, change: Any) -> None:
    data = _yaml(path)
    change(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


# Config


def test_people_grants_and_service_have_defaults(tmp_path: Path) -> None:
    config = make_stack(tmp_path).config
    assert config.people == []
    assert (config.grants.path, config.grants.keys) == ("ritvo-grants.db", "ritvo-grant-keys.json")
    assert (config.service.host, config.service.port) == ("127.0.0.1", 8740)
    assert config.service.ledger == "ritvo-service-ledger.db"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "10.1.2.3", "192.168.0.9", "::1"])
def test_a_local_or_private_service_host_is_accepted(tmp_path: Path, host: str) -> None:
    config = make_stack(tmp_path, service={"host": host}).config
    assert config.service.host == host


@pytest.mark.parametrize("host", ["0.0.0.0", "8.8.8.8", "example.com"])  # noqa: S104
def test_a_public_service_host_is_refused(tmp_path: Path, host: str) -> None:
    with pytest.raises(ConfigError) as caught:
        make_stack(tmp_path, service={"host": host})
    assert any("service.host" in problem for problem in caught.value.problems)


def test_a_subject_under_two_people_is_refused(tmp_path: Path) -> None:
    config_path = tmp_path / "ritvo.yaml"
    make_stack(tmp_path)
    data = _yaml(config_path)
    subject = {"issuer": "corp-idp", "id": "u-1"}
    data["people"] = [
        {"id": "ursula", "subjects": [subject]},
        {"id": "uma", "subjects": [subject]},
    ]
    with pytest.raises(ConfigError) as caught:
        parse_config(data)
    assert caught.value.problems == ["people.1.subjects.0: listed under more than one person"]


# Onboarding


def test_init_and_apply_make_the_grant_key_and_write_grant_keys(work: Path) -> None:
    _init(work)
    secrets = _secrets(work).read_text(encoding="utf-8")
    assert "RITVO__GRANT_SIGNING_KEY=" in secrets
    done = apply_config(_config(work))
    assert done.grant_key_id.startswith("grt-")
    keys = json.loads(done.grant_keys_path.read_text(encoding="utf-8"))["keys"]
    assert [key["kid"] for key in keys] == [done.grant_key_id]
    bundle_keys = json.loads(done.keys_path.read_text(encoding="utf-8"))["keys"]
    assert all(key["kid"].startswith("gos-") for key in bundle_keys)


def _statuses(work: Path) -> dict[str, list[tuple[str, str]]]:
    found: dict[str, list[tuple[str, str]]] = {}
    for check in check_config(_config(work)):
        found.setdefault(check.name, []).append((check.status, check.detail))
    return found


def test_check_covers_the_grant_key_and_ladders(work: Path) -> None:
    _init(work)
    apply_config(_config(work))
    found = _statuses(work)
    assert found["grant key"][0][0] == "ok" and found["grant keys"][0][0] == "ok"
    assert all(status == "ok" for status, _ in found["ladder"])


def test_check_fails_a_ladder_with_no_holder(work: Path) -> None:
    _init(work)
    apply_config(_config(work))
    _rewrite(_config(work), lambda d: d["ladders"].update(high=["nobody_holds_this"]))
    found = _statuses(work)
    assert ("FAIL", "tier high: no one holds nobody_holds_this") in found["ladder"]


def test_check_warns_when_the_ttl_ends_before_the_ladder(work: Path) -> None:
    _init(work)
    apply_config(_config(work))

    def short(data: dict[str, Any]) -> None:
        holder = next(iter(v for k, v in data["roles"].items() if k != "cool_off_minutes"))
        data["roles"]["second_role"] = holder
        data["ladders"]["high"] = [*data["ladders"]["high"], "second_role"]
        data["ladders"]["timeout_minutes"] = 30
        for tool in data["tools"]:
            if tool.get("tier") == "high":
                tool["approval_ttl_minutes"] = 10
                tool.pop("approvals", None)

    _rewrite(_config(work), short)
    warnings = [detail for status, detail in _statuses(work).get("ladder time", [])]
    assert warnings and "approval_ttl_minutes 10" in warnings[0]


def test_check_fails_people_with_an_unknown_issuer(work: Path) -> None:
    _init(work)
    apply_config(_config(work))
    _rewrite(
        _config(work),
        lambda d: d.update(people=[{"id": "zoe", "subjects": [{"issuer": "nope", "id": "z"}]}]),
    )
    assert ("FAIL", "zoe: nope is not a configured issuer") in _statuses(work)["people"]


def test_check_fails_with_no_grant_keys(work: Path) -> None:
    _init(work)
    apply_config(_config(work))
    (_config(work).parent / "ritvo-grant-keys.json").unlink()
    assert _statuses(work)["grant keys"][0][0] == "FAIL"


# The service


def test_the_service_needs_the_grant_key(tmp_path: Path) -> None:
    stack = make_stack(tmp_path)
    with pytest.raises(ServiceBuildError):
        build_service(tmp_path / "ritvo.yaml", stack.secrets)


def _service(tmp_path: Path) -> tuple[Any, Any]:
    stack = make_stack(tmp_path, edit=edit)
    stack.secrets.set(GRANT_KEY_PATH, new_seed())
    stack.secrets.set("ritvo/ep-keys/demo-mcp", "k")
    service = build_service(tmp_path / "ritvo.yaml", stack.secrets)
    return service, TestClient(service.app)


def test_a_message_whose_source_is_not_its_signer_is_refused(tmp_path: Path) -> None:
    service, client = _service(tmp_path)
    data = canonical(message(source="someone-else").model_dump(mode="json"))
    headers = sign("POST", "/v1/events", data, "demo-mcp", b"k")
    response = client.post("/v1/events", content=data, headers=headers)
    assert response.status_code == 400 and response.json() == {"error": "invalid_message"}
    service.close()


def test_an_ask_requested_opens_an_ask_and_decisions_need_the_hmac(tmp_path: Path) -> None:
    service, client = _service(tmp_path)
    sent = message()
    data = canonical(sent.model_dump(mode="json"))
    response = client.post(
        "/v1/events", content=data, headers=sign("POST", "/v1/events", data, "demo-mcp", b"k")
    )
    assert response.status_code == 200
    assert len(service.asks.pending_for("dana", time.time())) == 1
    assert client.get("/v1/decisions").status_code == 401
    path = "/v1/decisions?after=0"
    signed = client.get(path, headers=sign("GET", path, b"", "demo-mcp", b"k"))
    assert signed.json() == {"decisions": [], "next": 0}
    service.close()


# The approval commands


def _approval_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Any, str]:
    stack = make_stack(tmp_path, edit=edit)
    config_path = tmp_path / "ritvo.yaml"
    secrets = open_secrets(load_config(config_path))  # the in-memory keyring of the tests
    secrets.set(GRANT_KEY_PATH, new_seed())
    assert stack.config.service.approver_keys == "ritvo-approver-keys.json"
    result = runner.invoke(app, ["approver", "key", "dana", "--config", str(config_path)])
    assert result.exit_code == 0, result.output
    assert "Made the key of dana" in result.output and "Added it to" in result.output
    service = build_service(config_path, secrets)
    eid = service.asks.open(message(), time.time())

    def client(base_url: str, timeout: float) -> TestClient:
        return TestClient(service.app, base_url=base_url)

    monkeypatch.setattr("ritvo.cli.approvals.httpx.Client", client)
    return config_path, service, eid


def test_approver_key_is_idempotent_and_refuses_a_different_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, service, _ = _approval_setup(tmp_path, monkeypatch)
    again = runner.invoke(app, ["approver", "key", "dana", "--config", str(config_path)])
    assert again.exit_code == 0 and "already holds it" in again.output
    keys_file = tmp_path / "ritvo-approver-keys.json"
    data = json.loads(keys_file.read_text(encoding="utf-8"))
    data["keys"][0]["x"] = "A" * 43
    keys_file.write_text(json.dumps(data), encoding="utf-8")
    refused = runner.invoke(app, ["approver", "key", "dana", "--config", str(config_path)])
    assert refused.exit_code == 1 and "different key" in refused.output
    service.close()


def test_approve_lists_shows_and_approves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path, service, eid = _approval_setup(tmp_path, monkeypatch)
    listed = runner.invoke(app, ["approve", "--list", "--config", str(config_path)])
    assert listed.exit_code == 0, listed.output
    assert eid in listed.output and "1 open ask(s) for dana" in listed.output
    no = runner.invoke(app, ["approve", eid, "--config", str(config_path)], input="n\n")
    assert no.exit_code == 1 and "Nothing was decided" in no.output
    missing = runner.invoke(app, ["approve", eid, "--yes", "--config", str(config_path)])
    assert missing.exit_code == 1 and "rationale_required" in missing.output
    done = runner.invoke(
        app,
        ["approve", eid, "--yes", "--rationale", "inside the band", "--config", str(config_path)],
    )
    assert done.exit_code == 0, done.output
    assert f"Approved {eid}; grant g-" in done.output
    service.close()


def test_approver_enrol_prints_a_code_the_page_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, service, _ = _approval_setup(tmp_path, monkeypatch)
    done = runner.invoke(app, ["approver", "enrol", "dana", "--config", str(config_path)])
    assert done.exit_code == 0, done.output
    code = done.output.split("Code for dana: ")[1].split()[0]
    assert "http://localhost:8740/enrol" in done.output and "Valid until" in done.output
    page = TestClient(service.app, base_url="http://localhost:8740")
    options = page.post(
        "/ui/enrol/options",
        json={"person": "dana", "code": code},
        headers={"Origin": "http://localhost:8740"},
    )
    assert options.status_code == 200
    service.close()


def test_approver_enrol_needs_the_approver_key_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, service, _ = _approval_setup(tmp_path, monkeypatch)
    refused = runner.invoke(app, ["approver", "enrol", "hugo", "--config", str(config_path)])
    assert refused.exit_code == 1 and "ritvo approver key" in refused.output
    service.close()


def test_approve_needs_an_id_or_list(tmp_path: Path) -> None:
    make_stack(tmp_path, edit=edit)
    result = runner.invoke(app, ["approve", "--config", str(tmp_path / "ritvo.yaml")])
    assert result.exit_code == 1 and "--list" in result.output


def test_approve_with_no_approver_key_here(tmp_path: Path) -> None:
    make_stack(tmp_path, edit=edit)
    result = runner.invoke(app, ["approve", "--list", "--config", str(tmp_path / "ritvo.yaml")])
    assert result.exit_code == 1 and "ritvo approver key" in result.output
