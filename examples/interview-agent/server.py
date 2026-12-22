"""The interview of docs/SPEC.md section 8.6, as an MCP server an assistant can drive.

An assistant lists the questions still open and records an answer to one at a time. Ritvo
governs it like any other agent: it has a registered owner, two low-risk tools and no tool that
approves, signs, applies or publishes anything, and the middleware writes each call to the
ledger. The operator fixes both paths below when the server starts; the assistant passes only a
question ID and a reply. Run it with the two variables set:

    RITVO_INTERVIEW_ANSWERS=answers.yaml RITVO_INTERVIEW_PROPOSALS=proposals ...

Fictional tools for a fictional organisation; nothing here touches a real system.
"""

import os
from pathlib import Path

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import AnyHttpUrl

from ritvo.diagnostic.review.interview import Proposals
from ritvo.enforcement.mcp_middleware import protect, token_verifier

CONFIG = os.environ.get("RITVO_CONFIG", "ritvo.yaml")
interview = Proposals(
    Path(os.environ["RITVO_INTERVIEW_ANSWERS"]), Path(os.environ["RITVO_INTERVIEW_PROPOSALS"])
)

server = MCPServer(
    "interview",
    token_verifier=token_verifier(CONFIG),
    auth=AuthSettings(
        issuer_url=AnyHttpUrl("https://idp.example.com"),
        resource_server_url=AnyHttpUrl("http://localhost:8000/mcp"),
        validate_token_resource=False,
    ),
)


@server.tool(name="interview.open_questions")
def open_questions() -> list[dict[str, object]]:
    """The gap review questions that have no answer yet, each with the replies it accepts."""
    return interview.open_questions()


@server.tool(name="interview.record_answer")
def record_answer(question_id: str, reply: str) -> dict[str, object]:
    """Record a person's reply to one open question. It is stored as asserted, never as evidence."""
    return interview.record_answer(question_id, reply)


protection = protect(server, CONFIG)
