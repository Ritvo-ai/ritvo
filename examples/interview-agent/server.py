"""The interview of docs/SPEC.md section 8.6, as an MCP server an assistant can drive.

An assistant lists the questions still open and records an answer to one at a time. Ritvo
governs it like any other agent: it has a registered owner, two low-risk tools and no tool that
approves, signs, applies or publishes anything, and the middleware writes each call to the
ledger. The operator fixes both paths below when the server starts; the assistant passes only a
question ID and a reply. To see it work, set the two variables and run the demo:

    RITVO_INTERVIEW_ANSWERS=examples/interview-agent/answers.yaml \
    RITVO_INTERVIEW_PROPOSALS=interview-proposals ritvo demo examples/interview-agent

Use a new proposals folder for each run: an answer that exists is never changed, so a second run
into the same folder has its scripted answer refused.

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


def _path(variable: str) -> Path:
    value = os.environ.get(variable)
    if not value:
        raise SystemExit(
            "set RITVO_INTERVIEW_ANSWERS (the answers file to read) and "
            "RITVO_INTERVIEW_PROPOSALS (a new folder to write) before starting the interview server"
        )
    return Path(value)


interview = Proposals(_path("RITVO_INTERVIEW_ANSWERS"), _path("RITVO_INTERVIEW_PROPOSALS"))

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
