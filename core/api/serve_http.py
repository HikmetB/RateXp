"""core's API: send the plugin its settings and every client the evals, parse a person's reply
into eval values, store eval values and consented trajectories, and serve the SDK files, the
plugins' hook files and the docs site; and serve the MCP server at /mcp."""

from __future__ import annotations

import io
import json
import logging
import os
import shlex
import tarfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from api.build_trajectory import jsonl_to_atif
from api.ingest_records import ingest_feedback, ingest_transcript
from api.limit_request_rate import RateLimiter
from api.record_schemas import Feedback, ReplyToParse, Transcript
from api.serve_mcp import MCP_ROUTE, run_mcp
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from load_config import (
    DEFAULT_SURVEY_EVAL,
    DEFAULT_SURVEY_EVERY,
    EVALS,
    MAX_BODY_BYTES,
    RATE_LIMIT_PER_MINUTE,
    Eval,
)
from modules.atif_conversion.convert_to_atif import convert_to_atif
from modules.eval_parsing import parse_eval_values as eval_parsing
from modules.redaction.redact_trajectory import warm_up_redaction
from modules.write.dispatch_to_adapters import WriteError, close_adapters, prepare_adapters
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartException
from starlette.middleware.base import BaseHTTPMiddleware

# core/, one level up from this package. Resolved from __file__ so the working
# directory doesn't matter.
CORE_DIR = Path(__file__).resolve().parent.parent
# The plugins of the coding agents, beside core/ in the repo. The Dockerfile copies the files
# core reads to the same place beside /app, so these paths hold in the image too.
PLUGINS_DIR = CORE_DIR.parent / "plugins"
# The Claude Code plugin's manifest. The Cursor plugin always has the same version.
PLUGIN_MANIFEST = PLUGINS_DIR / "claude-code" / ".claude-plugin" / "plugin.json"
# The newest plugin version. A hook from an older plugin shows the user how to update.
PLUGIN_VERSION: str = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))["version"]
# The RateXp SDK, one file per language, for any agent to ask for a rating where the run
# happened (see sdk/base/sdk_contract.md). pip and npm ship the same files; core serves them
# too, for a download with this core's address inside.
SDK_PY = CORE_DIR / "sdk" / "python" / "ratexp.py"
SDK_TS = CORE_DIR / "sdk" / "typescript" / "ratexp.ts"
# The hosted core's address, a double-quoted literal once in each SDK file: the default that
# pip and npm ship. A download from this core gets this core's own address in its place.
SDK_CORE_URL_LITERAL = '"https://ratexp-core.azurewebsites.net"'
# The hook script and the hook list of each plugin, by their paths in the plugin folder, with
# the file that holds the plugin's version: what a plugin overwrites to update itself.
CLAUDE_CODE_HOOK_FILES = ("ratexp-claude.sh", ".claude-plugin/plugin.json")
CURSOR_HOOK_FILES = ("ratexp-cursor.sh", "hooks/hooks.json", ".cursor-plugin/plugin.json")
# The hosted core's address, one line in each hook script: the default the marketplace ships.
# A download from this core gets this core's own address in its place.
HOOK_CORE_URL_LINE = b"\nDEFAULT_URL=https://ratexp-core.azurewebsites.net\n"
PUBLIC_URL = os.environ.get("RATEXP_PUBLIC_URL", "http://localhost:8000").rstrip("/")

logger = logging.getLogger(__name__)

_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE)
BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Build and prepare the enabled write adapters now, so the PostgreSQL migrations run
    # before the RateXp app reads a table they change. Both are best-effort (a bad adapter
    # is skipped, one that is not ready tries again on its first write), so this never
    # crash-loops at boot.
    try:
        prepare_adapters()
    except Exception:  # noqa: BLE001 - a destination may not be ready at boot
        pass
    # In the background, so core answers /healthz while presidio loads its models.
    threading.Thread(target=warm_up_redaction, name="warm-up-redaction", daemon=True).start()
    async with run_mcp():
        yield
    close_adapters()


app = FastAPI(title="ratexp-core", version="1.0.0", lifespan=lifespan)


class SecurityMiddleware(BaseHTTPMiddleware):
    """Caps request body size, rate-limits per client IP, adds safe headers."""

    async def dispatch(self, request: Request, call_next):
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return PlainTextResponse("request body too large", status_code=413)

        client_ip = (request.client.host if request.client else "") or "unknown"
        # AI apps such as claude.ai reach /mcp from a few shared addresses, so each MCP
        # session counts on its own.
        mcp_session = request.headers.get("mcp-session-id") if request.url.path == "/mcp" else None
        if not _limiter.allow(f"mcp:{mcp_session}" if mcp_session else client_ip):
            return PlainTextResponse("rate limit exceeded", status_code=429)

        # Enforce the cap for streamed uploads without Content-Length too.
        if request.method in BODY_METHODS:
            body = bytearray()
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    return PlainTextResponse("request body too large", status_code=413)
            # Starlette replays the cached body to the route.
            request._body = bytes(body)

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response


app.add_middleware(SecurityMiddleware)


async def _read_body(request: Request) -> dict:
    """Read JSON (seeder) or text form fields (hook), normalizing an optional score."""
    ct = (request.headers.get("content-type") or "").lower()
    if not ct.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
        try:
            data = await request.json()
        except (ValueError, RecursionError) as e:  # bad syntax, bad UTF-8, absurd nesting
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "body is not valid JSON"
            ) from e
        if not isinstance(data, dict):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "JSON body must be an object")
        return data
    try:
        # A transcript is one text field and may exceed Starlette's default 1 MiB.
        async with request.form(max_part_size=MAX_BODY_BYTES) as form:
            data = {name: value for name, value in form.multi_items() if isinstance(value, str)}
    except (ValueError, MultiPartException) as e:  # truncated or malformed parts
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "body is not a valid form") from e
    score = data.pop("score", "").strip()
    if score:
        if score not in {"1", "2"}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "score must be 1 or 2")
        data["score"] = int(score)
    return data


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/get-core-settings")
def get_core_settings() -> dict:
    """What the plugin's hooks ask for at session start: the evals, the default eval,
    how many turns pass between surveys, and the newest plugin version."""
    return {
        "plugin_version": PLUGIN_VERSION,
        "every": DEFAULT_SURVEY_EVERY,
        "default_eval": DEFAULT_SURVEY_EVAL,
        "evals": _evals_as_json(),
    }


def _evals_as_json() -> list[dict]:
    return [{"name": name, **survey._asdict()} for name, survey in EVALS.items()]


@app.get("/get-evals")
def get_evals() -> dict:
    """The evals this core asks: the default eval, and each eval's text and its two values
    with what they mean."""
    return {"default_eval": DEFAULT_SURVEY_EVAL, "evals": _evals_as_json()}


def _serve_sdk_file(path: Path) -> str:
    """An SDK file, with this core's address as the one it talks to by default."""
    return path.read_text(encoding="utf-8").replace(SDK_CORE_URL_LITERAL, json.dumps(PUBLIC_URL))


@app.get("/get-python-sdk", response_class=PlainTextResponse)
def get_python_sdk() -> str:
    """The Python SDK: your own agent asks for a rating where the run happened."""
    return _serve_sdk_file(SDK_PY)


@app.get("/get-typescript-sdk", response_class=PlainTextResponse)
def get_typescript_sdk() -> str:
    """The TypeScript SDK: your own agent asks for a rating where the run happened."""
    return _serve_sdk_file(SDK_TS)


def _hooks_archive(plugin: str, paths: tuple[str, ...]) -> Response:
    """A .tar.gz of the files at `paths` in plugins/<plugin>/, each at its path in the plugin
    and with its file mode; a hook script with this core's address as its default."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in paths:
            source = PLUGINS_DIR / plugin / path
            data = source.read_bytes().replace(
                HOOK_CORE_URL_LINE, f"\nDEFAULT_URL={shlex.quote(PUBLIC_URL)}\n".encode()
            )
            member = tarfile.TarInfo(path)
            member.size, member.mode, member.mtime = (
                len(data),
                source.stat().st_mode & 0o777,
                time.time(),
            )
            archive.addfile(member, io.BytesIO(data))
    return Response(
        buffer.getvalue(),
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="ratexp-{plugin}-hooks.tar.gz"'},
    )


@app.get("/get-claude-code-hooks")
def get_claude_code_hooks() -> Response:
    """The Claude Code plugin's hook script and its hook list (in plugin.json, with the
    version), as a .tar.gz to unpack over the plugin folder."""
    return _hooks_archive("claude-code", CLAUDE_CODE_HOOK_FILES)


@app.get("/get-cursor-hooks")
def get_cursor_hooks() -> Response:
    """The Cursor plugin's hook script, its hook list (hooks.json) and its plugin.json (the
    version), as a .tar.gz to unpack over the plugin folder."""
    return _hooks_archive("cursor", CURSOR_HOOK_FILES)


def _offered_evals(names: list[str] | None) -> dict[str, Eval]:
    """The evals a reply can answer: the named ones, or every eval with the default first;
    422 for a name not in evals/."""
    if not names:
        names = [DEFAULT_SURVEY_EVAL, *(name for name in EVALS if name != DEFAULT_SURVEY_EVAL)]
    unknown = [name for name in names if name not in EVALS]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"unknown eval {unknown[0]!r}; use any of {list(EVALS)}",
        )
    return {name: EVALS[name] for name in names}


@app.post("/parse-eval-values")
async def parse_eval_values(request: Request) -> dict:
    """Read the eval values out of a person's reply in their own words: true for an eval's
    good label, false for its bad one. Stores nothing.

    200 with the eval values, an empty object when the reply answers no eval. 503 when this
    core cannot read replies (config.yaml sdk.enabled is off, or the AI model's endpoint is
    not set), 502 when the model fails.
    """
    data = await _read_body(request)
    try:
        reply = ReplyToParse(**data)
    except ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, e.errors()) from e
    offered = _offered_evals(reply.evals)
    if not eval_parsing.is_eval_parsing_on():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "this core cannot read replies: sdk.enabled is off, or the AI model is not set up",
        )
    # Reading the reply waits on a model; in a worker thread, so other requests go on meanwhile.
    try:
        eval_values = await run_in_threadpool(eval_parsing.parse_eval_values, reply.reply, offered)
    except Exception as e:
        logger.warning("the AI model could not read a reply", exc_info=True)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"could not read the reply: {e!r}") from e
    return {"eval_values": eval_values}


@app.post("/post-eval", status_code=status.HTTP_201_CREATED)
async def post_eval(request: Request) -> dict[str, str]:
    """Store the value a person gave one eval: an optional score (1 = good, 2 = bad) and
    comment, labeled."""
    data = await _read_body(request)
    try:
        record = Feedback(**data)
    except ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, e.errors()) from e
    # Labeling waits on a model; in a worker thread, so other requests go on meanwhile.
    try:
        await run_in_threadpool(ingest_feedback, record)
    except WriteError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e
    return {"status": "stored"}


@app.post("/post-trajectory", status_code=status.HTTP_201_CREATED)
async def post_trajectory(request: Request) -> dict[str, str]:
    """Store a consented trajectory supplied as raw JSONL, a message list or an ATIF object.
    The eval value's score and comment may come along: core labels the conversation with
    them, and stores neither on the trajectory."""
    data = await _read_body(request)
    raw = data.pop("transcript", None)
    messages = data.pop("messages", None)
    session_id = str(data.get("session_id") or "") or None
    agent = str(data.get("agent") or "")
    if raw is not None:
        raw = str(raw)
        if not raw.strip():
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "empty transcript")
        data["atif"] = jsonl_to_atif(raw, session_id=session_id, agent=agent)
    elif messages is not None:
        try:
            data["atif"] = convert_to_atif(messages, session_id=session_id, agent=agent)
        except ValueError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e
    try:
        record = Transcript(**data)
    except ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, e.errors()) from e
    # ingest_transcript size-limits, redacts (fail-closed), then stores. A dropped
    # upload is a 502; nothing accepting it is a 503. The rating is already safe.
    try:
        await run_in_threadpool(ingest_transcript, record)
    except WriteError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e
    except Exception as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"transcript ingest failed: {e!r}") from e
    return {"status": "stored"}


# The MCP server (api/serve_mcp.py), next to the routes above.
app.router.routes.append(MCP_ROUTE)

# The docs site docs-server/ builds. core's Dockerfile builds it into the image at the
# same path relative to core/ as on a dev machine. Mounted last so it never shadows a
# route above, and only where it was built, so core still starts without it.
GUIDE_DIR = CORE_DIR.parent / "docs-server" / "site"
if GUIDE_DIR.is_dir():
    app.mount("/guide", StaticFiles(directory=GUIDE_DIR, html=True), name="guide")
