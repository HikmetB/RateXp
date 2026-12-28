"""core's MCP server at /mcp: an AI app without the RateXp plugin (claude.ai, ChatGPT, VS Code,
...) posts the evals to the person it works for and stores the values the person gives, and
the conversation when the person says yes.

Three tools, named like core's API: get_evals, post_eval and post_trajectory, and a rate prompt
that the person runs to rate at any time. Post only: nothing stored can be read through /mcp.
The AI the person talks to reads the person's reply and fills post_eval's value itself; the
person's words go along as the comment. The AI of a chat app writes the conversation out; Claude
Code and the Cursor CLI run a command that uploads their session file to /post-trajectory, so
the file never passes through the AI (see api/build_mcp_trajectory.py).

api/serve_http.py adds MCP_ROUTE to core's routes, runs run_mcp() in its lifespan and hands each
upload to ingest_uploaded_session_file(); its middleware caps each body and rate-limits each
MCP session on its own.
"""

from __future__ import annotations

import random
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal, NotRequired, TypedDict

from anyio import to_thread
from api.build_mcp_trajectory import atif_of_session_file, atif_of_written_messages
from api.ingest_records import ingest_feedback, ingest_transcript
from api.record_schemas import Feedback, Transcript
from load_config import (
    DEFAULT_SURVEY_EVAL,
    DEFAULT_SURVEY_EVERY,
    EVALS,
    MCP_ENABLED,
    MCP_INSTRUCTIONS,
    MCP_RATE_PROMPT,
    MCP_TRAJECTORIES,
    PUBLIC_URL,
)
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from modules.redaction import redact_trajectory
from modules.write.dispatch_to_adapters import WriteError
from pydantic import Field
from starlette.responses import PlainTextResponse
from starlette.routing import Route

# The instructions and the rate prompt are config.yaml mcp.instructions and mcp.rate_prompt.
server = MCPServer("ratexp", instructions=MCP_INSTRUCTIONS)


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
    trajectory_consent: str | None


class StoredRating(TypedDict):
    status: str
    request_id: str


class MessageToStore(TypedDict):
    role: Annotated[
        Literal["user", "assistant", "tool"],
        Field(description="user for the person, assistant for you, tool for a tool's result."),
    ]
    content: Annotated[
        str, Field(description="The words, word for word; for a tool, a short result.")
    ]
    tool_name: NotRequired[
        Annotated[str, Field(description="Only on an assistant message: the tool you called.")]
    ]
    tool_input: NotRequired[
        Annotated[str, Field(description="Only with tool_name: the input of the call, as JSON.")]
    ]


class _KeptForAWhile[Kept]:
    """Values kept in memory for `seconds`, at most 10,000 of them. core runs as one process
    (core/Dockerfile), and the AI calls post_trajectory within minutes of post_eval."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._items: dict[str, tuple[float, Kept]] = {}

    def put(self, key: str, value: Kept) -> None:
        now = time.monotonic()
        # Same lifetime for each, so the oldest is first in line and the first to expire.
        while self._items and (
            len(self._items) >= 10_000 or next(iter(self._items.values()))[0] < now
        ):
            del self._items[next(iter(self._items))]
        self._items[key] = (now + self.seconds, value)

    def get(self, key: str) -> Kept | None:
        found = self._items.get(key)
        return found[1] if found and found[0] >= time.monotonic() else None

    def pop(self, key: str) -> Kept | None:
        found = self._items.pop(key, None)
        return found[1] if found and found[0] >= time.monotonic() else None


# The ratings that post_eval stored, by request_id, for post_trajectory.
_stored_ratings: _KeptForAWhile[Feedback] = _KeptForAWhile(3600)
# The ratings of each upload command that post_trajectory gave out, by its one-time token.
_uploads: _KeptForAWhile[list[Feedback]] = _KeptForAWhile(600)


# The docstring and the Field descriptions of each tool are what the AI of the app reads.
@server.tool()
def get_evals(
    end_of_task: Annotated[
        bool,
        Field(
            description="true when you finished a task and offer the evals on your own; "
            "false when the person asked to rate."
        ),
    ] = False,
) -> EvalsToPost:
    """The evals to post to the person, the default eval first: each with its name, its text,
    its good and its bad label, and what each label means. Post the evals only when ask is
    true. When trajectory_consent is set, post it after the evals, with Yes and No."""
    # About 1 in default_survey_every finished tasks gets ask true, as with the plugin's
    # surveys; the others get ask false and no evals. A person who asks always gets the evals.
    ask = not end_of_task or random.randrange(DEFAULT_SURVEY_EVERY) == 0
    return {
        "ask": ask,
        "evals": _evals_default_first() if ask else [],
        "trajectory_consent": _trajectory_consent() if ask and MCP_TRAJECTORIES else None,
    }


def _trajectory_consent() -> str:
    """The line that asks the person to store the conversation. It says that personal data
    is masked only while redaction runs: the flag of the module that masks it."""
    if redact_trajectory.REDACTION_ENABLED:
        return "Store this conversation with your ratings? Personal data is masked before it is stored."
    return "Store this conversation with your ratings?"


def _evals_default_first() -> list[EvalToPost]:
    names = [DEFAULT_SURVEY_EVAL, *(name for name in EVALS if name != DEFAULT_SURVEY_EVAL)]
    # The hooks put the session or the skill in place of {subject}; these evals are about
    # the AI's work, so "it", as in the plugin's rating panel.
    return [
        {"name": name, **EVALS[name]._asdict(), "text": EVALS[name].text.replace("{subject}", "it")}
        for name in names
    ]


@server.tool()
async def post_eval(
    eval_name: Annotated[
        str,
        Field(description="The name of the eval from get_evals, never its text or its number."),
    ],
    value: Annotated[
        bool, Field(description="true for the good label of the eval, false for its bad label.")
    ],
    ctx: Context,
    comment: Annotated[
        str | None,
        Field(
            description="The whole reply of the person, word for word, the same for each eval "
            "of the reply. Do not shorten, split or reword the reply."
        ),
    ] = None,
    skill_name: Annotated[
        str | None,
        Field(
            description="The exact name of the skill whose run the person rates. Leave it out "
            "when the person rates the whole session."
        ),
    ] = None,
    model: Annotated[
        str | None,
        Field(
            description="The exact ID of the AI model that you run on, as your instructions "
            "give it: the model ID, not a display name. Without an ID, the name of the model "
            "that you know, also without a version. Leave it out only when you know no name "
            "for your model."
        ),
    ] = None,
) -> StoredRating:
    """Store the value that the person gave one eval. Call one time for each eval that the
    reply answers, never for an eval that the reply leaves out. Gives the request_id of the
    rating, for post_trajectory."""
    if eval_name not in EVALS:
        raise ToolError(f"unknown eval {eval_name!r}; use any of {list(EVALS)}")
    if skill_name is not None and not _is_skill_name(skill_name):
        raise ToolError(
            f"{skill_name!r} is not a skill name: send the name as you loaded the skill "
            "(letters, digits, _ : . -), or leave skill_name out for the whole session"
        )
    record = Feedback(
        agent=_agent_of(ctx, model),
        session_id=(ctx.headers or {}).get("mcp-session-id"),
        skill_name=skill_name,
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
    _stored_ratings.put(record.request_id, record)
    return {"status": "stored", "request_id": record.request_id}


@server.tool()
async def post_trajectory(
    request_ids: Annotated[
        list[str],
        Field(description="The request_id that post_eval gave for each rating of the reply."),
    ],
    messages: Annotated[
        list[MessageToStore] | None,
        Field(
            description="Leave out in Claude Code, the Cursor CLI and Grok Build: you get a "
            "command that uploads the session file. Elsewhere, or when the command fails: every message of "
            "the conversation before the evals, in order and word for word, with each tool call "
            "and a short result of it. Leave out all of the rating: the person's request to "
            "rate, your question what to rate, the evals, the reply that rates them and the "
            "calls of RateXp's tools."
        ),
    ] = None,
    skill_start: Annotated[
        int | None,
        Field(
            description="With messages, when a rating is for a skill run: the number of the "
            "message, counted from 1, where the run of the skill starts."
        ),
    ] = None,
) -> str:
    """Store the conversation with the ratings of the reply. Call only after the person said
    yes to trajectory_consent."""
    if not MCP_TRAJECTORIES:
        raise ToolError("this core stores no conversations from AI apps: mcp.trajectories is off")
    ratings = [_stored_ratings.get(request_id) for request_id in request_ids]
    if not ratings or None in ratings:
        raise ToolError(
            "unknown request_id: send the request_id that post_eval gave, within an hour, for "
            "each rating of the reply"
        )
    if messages is None:
        token = secrets.token_urlsafe(24)
        _uploads.put(token, ratings)
        return _upload_command(token)
    if skill_start is None and any(rating.skill_name for rating in ratings):
        raise ToolError("a rating is for a skill run: send skill_start")
    try:
        trajectories = [
            _trajectory_of(
                rating,
                atif_of_written_messages(
                    messages,
                    skill_start=skill_start if rating.skill_name else None,
                    session_id=rating.session_id,
                    agent=rating.agent,
                ),
            )
            for rating in ratings
        ]
    except ValueError as e:
        raise ToolError(str(e)) from e
    # Masking and labeling wait on models; in a worker thread, so other requests go on.
    try:
        await to_thread.run_sync(_ingest_each, trajectories)
    except WriteError as e:
        raise ToolError(f"RateXp stored no conversation: {e}") from e
    return f"stored the conversation with {len(trajectories)} ratings"


class UnknownUploadToken(Exception):
    """An upload_token that post_trajectory did not give out, or gave out and saw used or
    expired."""


def ingest_uploaded_session_file(upload_token: str, session_file: str) -> int:
    """Store what each rating of an upload command covers in the session file that the
    command sent; returns how many. Raises UnknownUploadToken, and ValueError for a file
    without the rating. One try for each token."""
    ratings = _uploads.pop(upload_token)
    if ratings is None:
        raise UnknownUploadToken(
            "unknown, used or expired upload_token: call post_trajectory again"
        )
    trajectories = [
        _trajectory_of(
            rating,
            atif_of_session_file(
                session_file,
                skill_name=rating.skill_name,
                session_id=rating.session_id,
                agent=rating.agent,
            ),
        )
        for rating in ratings
    ]
    _ingest_each(trajectories)
    return len(trajectories)


def _ingest_each(trajectories: list[Transcript]) -> None:
    """Mask, label and store each trajectory; built all before, so a file or a message list
    that core cannot cut stores nothing."""
    for trajectory in trajectories:
        ingest_transcript(trajectory)


def _upload_command(token: str) -> str:
    """The command that uploads the session file of Claude Code or the Cursor CLI, found by
    the ID of the session that each puts in the environment of its shell. Cursor became Grok
    Build: its CLI and its desktop app write Cursor's file under ~/.grok and set
    CURSOR_CONVERSATION_ID too, and can leave the file empty, so the first file with content."""
    cursor_file = 'agent-transcripts/"${CURSOR_CONVERSATION_ID:-none}"/*.jsonl'
    files = (
        '~/.claude/projects/*/"${CLAUDE_CODE_SESSION_ID:-none}".jsonl '
        f"~/.cursor/projects/*/{cursor_file} "
        f"~/.grok/agent-host/projects/*/{cursor_file} "
        f"~/.grok/agent-host-daemon/projects/*/{cursor_file}"
    )
    return (
        f'f=; for g in {files}; do test -s "$g" && f=$g && break; done; test -n "$f" && '
        f'curl -sS --fail-with-body --form-string upload_token={token} --form "transcript=<$f" '
        f"{PUBLIC_URL}/post-trajectory"
    )


def _trajectory_of(rating: Feedback, atif: dict) -> Transcript:
    """The trajectory record of a rating: under the rating's request_id, which links the two."""
    return Transcript(
        session_id=rating.session_id,
        skill_name=rating.skill_name,
        agent=rating.agent,
        eval_name=rating.eval_name,
        request_id=rating.request_id,
        score=rating.score,
        comment=rating.comment,
        atif=atif,
    )


# The shape the Claude Code hook accepts (plugins/claude-code/ratexp-claude.sh,
# skill_started), so the ratings of one skill from the MCP and from the plugin share a name.
_SKILL_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_:.-]{0,127}")


def _is_skill_name(name: str) -> bool:
    """RateXp's own rate command is no skill, as in the hook."""
    return bool(_SKILL_NAME.fullmatch(name)) and name != "ratexp" and not name.startswith("ratexp:")


def _agent_of(ctx: Context, model: str | None) -> str:
    """mcp:<client>, the client's own name in lower case with dashes (mcp:visual-studio-code),
    so the dashboards tell each app apart and from the plugin's ratings. Then, as one word,
    the model that the AI named: the dashboards read the model from the label's second word,
    as in "cursor gpt-5" of the Cursor hook. An app names only itself to core, so only the AI
    knows its model."""
    params = ctx.request_context.session.client_params
    name = params.client_info.name if params and params.client_info else ""
    agent = "mcp:" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "unknown")
    model_word = re.sub(r"[^a-z0-9._:-]+", "-", (model or "").lower()).strip("-")[:64]
    return f"{agent} {model_word}" if model_word else agent


@server.prompt(name="rate", description="Rate this conversation on RateXp's evals.")
def rate() -> str:
    return MCP_RATE_PROMPT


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
