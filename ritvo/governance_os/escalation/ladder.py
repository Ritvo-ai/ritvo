"""Which ladder an ask climbs (docs/SPEC.md sections 4.1 and 5.2, rule 3)."""

from typing import Any

from ritvo.config.schema import Config, Tool

DEFAULT_TIMEOUT_MINUTES = 30
DEFAULT_TTL_MINUTES = 15


def tool_of(config: Config, tool_id: str) -> Tool | None:
    return next((tool for tool in config.tools if tool.id == tool_id), None)


def tier_of(config: Config, tool_id: str) -> str:
    """The tool's tier; a tool that is not in the config is treated as `high`."""
    tool = tool_of(config, tool_id)
    return tool.tier if tool is not None and tool.tier is not None else "high"


def ttl_minutes(config: Config, tool_id: str) -> int:
    tool = tool_of(config, tool_id)
    if tool is None or tool.approval_ttl_minutes is None:
        return DEFAULT_TTL_MINUTES
    return tool.approval_ttl_minutes


def timeout_minutes(config: Config) -> int:
    if config.ladders is None or config.ladders.timeout_minutes is None:
        return DEFAULT_TIMEOUT_MINUTES
    return config.ladders.timeout_minutes


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def ladder_for(config: Config, tool_id: str, parameters: dict[str, Any] | None) -> list[str]:
    """The band's ladder when the tool has approval bands, otherwise the ladder of its tier."""
    tool = tool_of(config, tool_id)
    if tool is not None and tool.approvals is not None:
        bands = tool.approvals.bands
        value = _number((parameters or {}).get(tool.approvals.parameter))
        if value is not None:
            for band in bands:
                if band.up_to is None or value <= band.up_to:
                    return list(band.ladder)
        return list(bands[-1].ladder)
    if config.ladders is None:
        return []
    return list(getattr(config.ladders, tier_of(config, tool_id)) or [])


def usable(config: Config, ladder: list[str]) -> bool:
    """A ladder at least one of whose roles has a holder."""
    holders = config.role_holders()
    return any(holders.get(role) for role in ladder)
