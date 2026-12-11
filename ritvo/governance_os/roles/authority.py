"""Who may decide an ask (docs/SPEC.md section 5.4)."""

from typing import Any

from ritvo.adapter_contract.canonical import canonical, sha256_hex
from ritvo.config.schema import Config

DEFAULT_COOL_OFF_MINUTES = 60
_RULES = {"agents", "tools", "bindings", "policy_sections", "roles", "ladders", "people"}


def rules_digest(config: Config) -> str:
    """A hash of the parts of ritvo.yaml that say who may do what and who decides."""
    return sha256_hex(canonical(config.model_dump(mode="json", include=_RULES)))


def cooling_off(config: Config, person: str, rules_since: float, now: float) -> bool:
    """Whether this policy author must still wait before approving under rules that changed."""
    if person not in config.role_holders().get("policy_author", []):
        return False
    set_to = config.roles.cool_off_minutes if config.roles is not None else None
    return now < rules_since + (set_to or DEFAULT_COOL_OFF_MINUTES) * 60


def person_of(config: Config, subject: dict[str, Any] | None) -> str | None:
    """The person whose `people` subjects list this token subject, if any."""
    if subject is None:
        return None
    for person in config.people:
        for listed in person.subjects:
            if listed.issuer == subject.get("issuer") and listed.id == subject.get("id"):
                return person.id
    return None


def eligible_step(config: Config, ladder: list[str], step: int, person: str) -> int | None:
    """The first step, at or after the current one, whose role this person holds (1-based)."""
    holders = config.role_holders()
    for index in range(step - 1, len(ladder)):
        if person in holders.get(ladder[index], []):
            return index + 1
    return None


def refusal(config: Config, ask: dict[str, Any], person: str) -> tuple[int | None, str | None]:
    """The step the person decides at, or the code that refuses them, in the order of 5.2."""
    step = eligible_step(config, ask["ladder"], ask["step"], person)
    if step is None:
        return None, "not_eligible"
    if ask["tier"] == "low":
        return step, None
    principal = ask["principal"]
    if principal.get("owner") == person:
        return None, "owner_of_agent"
    subject = principal.get("subject")
    if subject is not None and (
        person_of(config, subject) == person or subject.get("id") == person
    ):
        return None, "requester"
    return step, None
