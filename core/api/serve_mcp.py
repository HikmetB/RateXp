"""core's MCP server at /mcp: an AI app without the RateXp plugin (claude.ai, ChatGPT, VS Code,
...) posts the evals to the person it works for and stores the values the person gives.

Two tools, named like core's API: get_evals and post_eval, and a rate prompt that the person
runs to rate at any time. Post only: nothing stored can be read through /mcp, and no
conversation goes along. The AI the person talks to reads the person's reply and fills
post_eval's value itself; the person's words go along as the comment.

api/serve_http.py adds MCP_ROUTE to core's routes and runs run_mcp() in its lifespan; its
middleware caps each body and rate-limits each MCP session on its own.
"""

from __future__ import annotations

import random
import re
import uuid
from contextlib import asynccontextmanager
from typing import TypedDict

from anyio import to_thread
from api.ingest_records import ingest_feedback
from api.record_schemas import Feedback
from load_config import DEFAULT_SURVEY_EVAL, DEFAULT_SURVEY_EVERY, EVALS, MCP_ENABLED
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from modules.write.dispatch_to_adapters import WriteError
from starlette.responses import PlainTextResponse
from starlette.routing import Route

INSTRUCTIONS = """\
RateXp collects human evals: the person you work for rates your work on a few evals. Each \
eval has a text and two values, a good one and a bad one.

- When you finish a task, call get_evals with end_of_task true. Post the evals to the person \
only when the answer has ask true.
- When the person asks to rate, or runs the rate prompt, call get_evals and post the evals.
- Post each eval as its text with its good and bad label, for example "Overall, are you \
satisfied and did it meet your expectations? True / False", and invite a comment.
- When the person replies, call post_eval once for each eval that the reply answers: value \
true for the good label, false for the bad label, and the person's words as the comment.
- Never pick a value that the person did not give. Skip an eval that the reply leaves out. If \
the reply answers no eval, carry on with the conversation."""

server = MCPServer("ratexp", instructions=INSTRUCTIONS)


class EvalToPost(TypedDict):
    name: str
    text: str
    good_label: str
    good_description: str
    bad_label: str
    bad_description: str


class EvalsToPost(TypedDict):
    ask: bool
    evals: list[EvalToPost]


@server.tool()
def get_evals(end_of_task: bool = False) -> EvalsToPost:
    """The evals to post to the person, the default eval first: each with its text, its good
    and its bad label, and what each label means.

    end_of_task: true when you finished a task and offer the evals on your own. core then
    rolls a dice: about 1 in default_survey_every tasks gets ask true, the others ask false
    and no evals. False when the person asked to rate: ask is always true.
    """
    ask = not end_of_task or random.randrange(DEFAULT_SURVEY_EVERY) == 0
    return {"ask": ask, "evals": _evals_default_first() if ask else []}


def _evals_default_first() -> list[EvalToPost]:
    names = [DEFAULT_SURVEY_EVAL, *(name for name in EVALS if name != DEFAULT_SURVEY_EVAL)]
    # The hooks put the session or the skill in place of {subject}; these evals are about
    # the AI's work, so "it", as in the plugin's rating panel.
    return [
        {"name": name, **EVALS[name]._asdict(), "text": EVALS[name].text.replace("{subject}", "it")}
        for name in names
    ]


@server.tool()
async def post_eval(eval_name: str, value: bool, ctx: Context, comment: str | None = None) -> str:
    """Store the value that the person gave one eval: value true for the eval's good label,
    false for its bad label. comment: the person's words. Call once for each eval that the
    person answered, never for an eval that the person left out.
    """
    if eval_name not in EVALS:
        raise ToolError(f"unknown eval {eval_name!r}; use any of {list(EVALS)}")
    record = Feedback(
        agent=_agent_of(ctx),
        session_id=(ctx.headers or {}).get("mcp-session-id"),
        eval_name=eval_name,
        score=1 if value else 2,
        comment=comment,
        request_id=str(uuid.uuid4()),
    )
    # Labeling waits on a model; in a worker thread, so other requests go on meanwhile.
    try:
        await to_thread.run_sync(ingest_feedback, record)
    except WriteError as e:
        raise ToolError(f"RateXp stored nothing: {e}") from e
    return "stored"


def _agent_of(ctx: Context) -> str:
    """mcp:<client>, the client's own name in lower case with dashes (mcp:visual-studio-code),
    so the dashboards tell each app apart and from the plugin's ratings."""
    params = ctx.request_context.session.client_params
    name = params.client_info.name if params and params.client_info else ""
    return "mcp:" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "unknown")


@server.prompt(name="rate", description="Rate this conversation on RateXp's evals.")
def rate() -> str:
    return (
        "Call RateXp's get_evals tool and post the evals to me. When I reply, call post_eval "
        "once for each eval that I answered, with my words as the comment."
    )


class _McpEndpoint:
    """The ASGI app at /mcp: hands each request to the session manager of the running core,
    or answers 404 when config.yaml mcp.enabled is off."""

    async def __call__(self, scope, receive, send) -> None:
        if not MCP_ENABLED:
            await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
            return
        await server.session_manager.handle_request(scope, receive, send)


MCP_ROUTE = Route("/mcp", endpoint=_McpEndpoint())


@asynccontextmanager
async def run_mcp():
    """Run the MCP sessions for as long as core runs. A session manager runs one time only,
    so each start of core builds a new one."""
    server.streamable_http_app(
        # Plain JSON answers: no tool streams, and no request needs the client mid-call.
        json_response=True,
        # The rebinding check guards a server on the user's own machine. core is a public
        # server without login, reached under any host name.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    async with server.session_manager.run():
        yield
