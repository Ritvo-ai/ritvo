"""S09: a policy change that widens reach is flagged (docs/SPEC.md section 10)."""

from pathlib import Path

import yaml
from conftest import make_stack, write_enforcement_files

from ritvo.cli.onboarding import Check, check_config


def _authority(checks: list[Check]) -> list[tuple[str, str]]:
    return [(c.status, c.detail) for c in checks if c.name == "authority diff"]


def test_s09_a_change_that_widens_reach_is_flagged_at_the_most_sensitive_tier(
    tmp_path: Path,
) -> None:
    stack = make_stack(tmp_path)
    path = write_enforcement_files(stack, tmp_path)
    before = _authority(check_config(path, secrets=stack.secrets))
    assert before == [("ok", "nothing wider than the applied bundle")]

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["bindings"].append(
        {"agent": "acme.reporting", "tool": "ledger.adjust", "decision": "allow"}
    )
    data["bindings"].append(
        {"agent": "acme.reporting", "tool": "broker.order", "decision": "ask", "owner_team": "risk"}
    )
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    after = _authority(check_config(path, secrets=stack.secrets))
    assert {status for status, _ in after} == {"warn"}
    details = [detail for _, detail in after]
    assert "new_reach: acme.reporting on ledger.adjust (allow)" in details
    assert "new_reach: acme.reporting on broker.order (ask)" in details
    assert "sign-off tier high; owner teams: risk" in details
    assert "no owner_team for: ledger.adjust" in details
    assert "not checked: new_upstream, widened_scopes" in details
