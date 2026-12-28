"""The MCP server at /mcp: what an AI app without the plugin sees (the instructions, three
tools, the rate prompt), the dice of get_evals, what post_eval stores, the conversation that
post_trajectory stores (written out by the AI, or uploaded as a session file to
/post-trajectory), the mcp.enabled and mcp.trajectories switches and the rate limit of each MCP
session.

Each test speaks MCP's JSON-RPC over core's real HTTP stack. `captured_writes` and
`no_destination_accepts` come from conftest.py.
"""

from __future__ import annotations

import json
import re
import subprocess

import pytest
from api import serve_http, serve_mcp
from api.limit_request_rate import RateLimiter
from api.record_schemas import Feedback, Transcript
from fastapi.testclient import TestClient
from load_config import DEFAULT_SURVEY_EVAL, EVALS, MCP_INSTRUCTIONS
from modules.redaction import redact_trajectory

HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


class McpClient:
    """One MCP session against core, opened like an AI app opens one."""

    def __init__(self, http: TestClient, client_name: str = "Visual Studio Code") -> None:
        self.http = http
        self.calls = 0
        answer = self._post(
            {
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": client_name, "version": "1.0"},
                },
            },
            HEADERS,
        )
        self.init = answer.json()["result"]
        self.session_id = answer.headers["mcp-session-id"]
        self.headers = {
            **HEADERS,
            "mcp-session-id": self.session_id,
            "mcp-protocol-version": "2025-06-18",
        }
        self.http.post(
            "/mcp",
            headers=self.headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

    def _post(self, message: dict, headers: dict):
        self.calls += 1
        return self.http.post(
            "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": self.calls, **message}
        )

    def request(self, method: str, params: dict | None = None) -> dict:
        answer = self._post({"method": method, "params": params or {}}, self.headers)
        assert answer.status_code == 200, answer.text
        return answer.json()["result"]

    def call(self, tool: str, **arguments) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": arguments})


@pytest.fixture
def http(monkeypatch, captured_writes):
    """core with its lifespan running, as /mcp needs, its destinations stubbed and no rate
    limit."""
    monkeypatch.setattr(serve_http, "_limiter", RateLimiter(0))
    monkeypatch.setattr(serve_http, "prepare_adapters", lambda: None)
    monkeypatch.setattr(serve_http, "close_adapters", lambda: None)
    monkeypatch.setattr(serve_http, "warm_up_redaction", lambda: None)
    with TestClient(serve_http.app) as http:
        yield http


def test_an_ai_app_sees_ratexp_its_instructions_three_tools_and_the_rate_prompt(http):
    mcp = McpClient(http)
    assert mcp.init["serverInfo"]["name"] == "ratexp"
    assert mcp.init["instructions"] == MCP_INSTRUCTIONS, "config.yaml mcp.instructions"
    tools = {tool["name"]: tool for tool in mcp.request("tools/list")["tools"]}
    assert set(tools) == {"get_evals", "post_eval", "post_trajectory"}
    assert set(tools["post_eval"]["inputSchema"]["properties"]) == {
        "eval_name",
        "value",
        "comment",
        "skill_name",
        "model",
    }
    assert set(tools["post_trajectory"]["inputSchema"]["properties"]) == {
        "request_ids",
        "messages",
        "skill_start",
    }
    for tool in tools.values():
        for name, field in tool["inputSchema"]["properties"].items():
            assert field.get("description"), f"the AI reads what to send as {tool['name']} {name}"
    assert [prompt["name"] for prompt in mcp.request("prompts/list")["prompts"]] == ["rate"]


def test_the_rate_prompt_sends_the_words_of_config_yaml_as_the_person(http, monkeypatch):
    """An admin may reword the rate prompt in config.yaml mcp.rate_prompt."""
    monkeypatch.setattr(serve_mcp, "MCP_RATE_PROMPT", "Ruf get_evals auf, dann post_eval.")
    [message] = McpClient(http).request("prompts/get", {"name": "rate"})["messages"]
    assert message["role"] == "user"
    assert message["content"]["text"] == "Ruf get_evals auf, dann post_eval."


def test_asked_to_rate_get_evals_always_asks_with_every_eval_default_first(http):
    answer = McpClient(http).call("get_evals")["structuredContent"]
    assert answer["ask"] is True
    assert [e["name"] for e in answer["evals"]][0] == DEFAULT_SURVEY_EVAL
    assert sorted(e["name"] for e in answer["evals"]) == sorted(EVALS)
    first = answer["evals"][0]
    assert first["text"] == EVALS[DEFAULT_SURVEY_EVAL].text
    assert set(first) == {
        "name",
        "text",
        "good_label",
        "good_description",
        "bad_label",
        "bad_description",
    }


@pytest.mark.parametrize("roll, asks", [(0, True), (1, False)])
def test_at_the_end_of_a_task_core_rolls_one_in_n(http, monkeypatch, roll, asks):
    rolled = []
    monkeypatch.setattr(serve_mcp.random, "randrange", lambda n: rolled.append(n) or roll)
    answer = McpClient(http).call("get_evals", end_of_task=True)["structuredContent"]
    assert rolled == [serve_mcp.DEFAULT_SURVEY_EVERY], "the same N as the plugin's surveys"
    assert answer["ask"] is asks
    assert bool(answer["evals"]) is asks


@pytest.mark.parametrize("value, score", [(True, 1), (False, 2)])
def test_post_eval_stores_the_value_with_the_apps_name_and_the_mcp_session(
    http, captured_writes, value, score
):
    mcp = McpClient(http, client_name="Visual Studio Code")
    result = mcp.call(
        "post_eval", eval_name="human-satisfaction", value=value, comment="yes, but slow"
    )
    assert result["isError"] is False
    [record] = captured_writes
    assert isinstance(record, Feedback)
    assert (record.agent, record.eval_name, record.score, record.comment) == (
        "mcp:visual-studio-code",
        "human-satisfaction",
        score,
        "yes, but slow",
    )
    assert record.session_id == mcp.session_id
    assert record.skill_name is None
    assert result["structuredContent"] == {"status": "stored", "request_id": record.request_id}


def test_two_posts_are_two_ratings(http, captured_writes):
    mcp = McpClient(http, client_name="claude-ai")
    mcp.call("post_eval", eval_name="human-satisfaction", value=True)
    mcp.call("post_eval", eval_name="human-task-success", value=False)
    assert [r.agent for r in captured_writes] == ["mcp:claude-ai", "mcp:claude-ai"]
    assert len({r.request_id for r in captured_writes}) == 2


@pytest.mark.parametrize(
    "model, agent",
    [
        ({"model": "GPT-6.3 Astra Light"}, "mcp:chatgpt gpt-6.3-astra-light"),
        ({"model": "claude-opus-5-5"}, "mcp:chatgpt claude-opus-5-5"),
        ({"model": " "}, "mcp:chatgpt"),
        ({}, "mcp:chatgpt"),
    ],
)
def test_the_model_that_the_ai_names_is_the_second_word_of_the_agent(
    http, captured_writes, model, agent
):
    """The dashboards read the model there, as from the Cursor hook's "cursor gpt-5": an app
    names only itself to core."""
    McpClient(http, client_name="ChatGPT").call(
        "post_eval", eval_name="human-satisfaction", value=True, **model
    )
    assert [r.agent for r in captured_writes] == [agent]


@pytest.mark.parametrize("skill", ["poem-creator", "remotion:render", "v1.2_tool"])
def test_post_eval_with_a_skill_name_is_a_skill_rating(http, captured_writes, skill):
    """The same names the Claude Code hook accepts, so both ways in share a skill's rows."""
    mcp = McpClient(http)
    mcp.call("post_eval", eval_name="human-satisfaction", value=True, skill_name=skill)
    [record] = captured_writes
    assert record.skill_name == skill


@pytest.mark.parametrize(
    "skill", ["Poem Creator", "-poem", "poem/creator", "", "x" * 129, "ratexp", "ratexp:rate"]
)
def test_a_name_no_skill_has_is_an_error_and_stores_nothing(http, captured_writes, skill):
    """RateXp's own rate command is no skill, as in the hook."""
    mcp = McpClient(http)
    result = mcp.call("post_eval", eval_name="human-satisfaction", value=True, skill_name=skill)
    assert result["isError"] is True
    assert "not a skill name" in result["content"][0]["text"]
    assert captured_writes == []


def test_an_unknown_eval_is_an_error_that_names_the_known_ones(http, captured_writes):
    result = McpClient(http).call("post_eval", eval_name="nope", value=True)
    assert result["isError"] is True
    assert (
        "nope" in result["content"][0]["text"]
        and DEFAULT_SURVEY_EVAL in result["content"][0]["text"]
    )
    assert captured_writes == []


def test_a_rating_no_destination_accepts_is_an_error(http, no_destination_accepts):
    result = McpClient(http).call("post_eval", eval_name="human-satisfaction", value=True)
    assert result["isError"] is True
    assert "stored nothing" in result["content"][0]["text"]


def test_with_mcp_switched_off_core_answers_404(http, monkeypatch):
    monkeypatch.setattr(serve_mcp, "MCP_ENABLED", False)
    assert http.post("/mcp", headers=HEADERS, json={}).status_code == 404


def test_each_mcp_session_has_its_own_rate_limit(http, monkeypatch):
    """Apps such as claude.ai share a few addresses: one busy session must not stop another."""
    busy = McpClient(http)
    calm = McpClient(http)
    monkeypatch.setattr(serve_http, "_limiter", RateLimiter(2))
    busy.call("get_evals")
    busy.call("get_evals")
    over = http.post(
        "/mcp", headers=busy.headers, json={"jsonrpc": "2.0", "id": 99, "method": "tools/list"}
    )
    assert over.status_code == 429
    assert calm.call("get_evals")["isError"] is False


def _stateless_call(http: TestClient, client_name: str, tool: str, **arguments) -> dict:
    """One self-contained request of MCP 2026-07-28, as Claude Code sends it: no handshake,
    no session; the client names itself in the request."""
    answer = http.post(
        "/mcp",
        headers={
            **HEADERS,
            "mcp-protocol-version": "2026-07-28",
            "mcp-method": "tools/call",
            "mcp-name": tool,
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": arguments,
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientInfo": {"name": client_name, "version": "2"},
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        },
    )
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


def test_a_client_without_sessions_rates_too_and_each_rating_gets_its_own_session(
    http, captured_writes
):
    """MCP 2026-07-28 has no session: core fills in a session for each rating."""
    for value in (True, False):
        result = _stateless_call(
            http, "claude-code", "post_eval", eval_name="human-satisfaction", value=value
        )
        assert result["isError"] is False
    assert [(r.agent, r.score) for r in captured_writes] == [
        ("mcp:claude-code", 1),
        ("mcp:claude-code", 2),
    ]
    assert len({r.session_id for r in captured_writes}) == 2


# The conversation: get_evals asks for consent, post_trajectory stores it with the ratings.


@pytest.mark.parametrize("masking, says_masked", [(True, True), (False, False)])
def test_get_evals_asks_to_store_the_conversation_and_says_masked_only_while_masking_runs(
    http, monkeypatch, masking, says_masked
):
    monkeypatch.setattr(redact_trajectory, "REDACTION_ENABLED", masking)
    consent = McpClient(http).call("get_evals")["structuredContent"]["trajectory_consent"]
    assert consent.startswith("Store this conversation with your ratings?")
    assert ("Personal data is masked" in consent) is says_masked


def test_no_consent_without_evals_or_with_mcp_trajectories_off(http, monkeypatch):
    monkeypatch.setattr(serve_mcp.random, "randrange", lambda n: 1)
    mcp = McpClient(http)
    assert (
        mcp.call("get_evals", end_of_task=True)["structuredContent"]["trajectory_consent"] is None
    )
    monkeypatch.setattr(serve_mcp, "MCP_TRAJECTORIES", False)
    assert mcp.call("get_evals")["structuredContent"]["trajectory_consent"] is None


def _rate(mcp: McpClient, **rating) -> str:
    """post_eval one rating, as the AI does after the person's reply; its request_id."""
    result = mcp.call("post_eval", eval_name="human-satisfaction", value=True, **rating)
    assert result["isError"] is False, result
    return result["structuredContent"]["request_id"]


# A chat app's AI writes the conversation out. The skill run starts at message 2 and ends
# where the person speaks after the AI's answer: "Which mood?" asks, so "Fun" is in the run.
WRITTEN = [
    {"role": "user", "content": "Write a poem about rain."},
    {"role": "assistant", "content": "", "tool_name": "Skill", "tool_input": '{"skill": "poem"}'},
    {"role": "tool", "content": "Launching skill: poem"},
    {"role": "assistant", "content": "Which mood?"},
    {"role": "user", "content": "Fun"},
    {"role": "assistant", "content": "Puddle Party"},
    {"role": "user", "content": "Now a haiku about snow."},
    {"role": "assistant", "content": "Snow haiku"},
]


def _texts(atif: dict) -> list[str]:
    return [
        step.get("message") or step.get("observation") or step["tool_calls"][0]["name"]
        for step in atif["steps"]
    ]


def test_written_messages_are_stored_with_each_rating_and_a_skill_rating_gets_its_run(
    http, captured_writes
):
    mcp = McpClient(http, client_name="claude-ai")
    skill = _rate(mcp, skill_name="poem", comment="both: good, store it")
    session = _rate(mcp, comment="both: good, store it")
    result = mcp.call(
        "post_trajectory", request_ids=[skill, session], messages=WRITTEN, skill_start=2
    )
    assert result["isError"] is False, result
    trajectories = [r for r in captured_writes if isinstance(r, Transcript)]
    assert [t.request_id for t in trajectories] == [skill, session], "linked to each rating"
    assert [(t.agent, t.skill_name, t.score) for t in trajectories] == [
        ("mcp:claude-ai", "poem", 1),
        ("mcp:claude-ai", None, 1),
    ]
    assert _texts(trajectories[0].atif) == [
        "Skill",
        "Launching skill: poem",
        "Which mood?",
        "Fun",
        "Puddle Party",
    ]
    assert _texts(trajectories[1].atif) == [
        "Write a poem about rain.",
        "Skill",
        "Launching skill: poem",
        "Which mood?",
        "Fun",
        "Puddle Party",
        "Now a haiku about snow.",
        "Snow haiku",
    ]


def test_written_messages_carry_the_model_that_the_ai_named(http, captured_writes):
    mcp = McpClient(http, client_name="ChatGPT")
    request_id = _rate(mcp, model="GPT-6.3")
    mcp.call("post_trajectory", request_ids=[request_id], messages=WRITTEN)
    [trajectory] = [r for r in captured_writes if isinstance(r, Transcript)]
    assert trajectory.atif["agent"] == {"name": "mcp:chatgpt", "model_name": "gpt-6.3"}


@pytest.mark.parametrize(
    "arguments, complaint",
    [
        ({"request_ids": ["no-such-rating"], "messages": WRITTEN}, "unknown request_id"),
        ({"request_ids": [], "messages": WRITTEN}, "unknown request_id"),
        ({"messages": WRITTEN}, "send skill_start"),
        ({"messages": WRITTEN, "skill_start": 9}, "skill_start must be"),
    ],
    ids=["unknown rating", "no rating", "skill without start", "start too late"],
)
def test_post_trajectory_that_core_cannot_place_is_an_error_and_stores_nothing(
    http, captured_writes, arguments, complaint
):
    mcp = McpClient(http)
    arguments = {"request_ids": [_rate(mcp, skill_name="poem")], **arguments}
    result = mcp.call("post_trajectory", **arguments)
    assert result["isError"] is True
    assert complaint in result["content"][0]["text"]
    assert not [r for r in captured_writes if isinstance(r, Transcript)]


def test_with_mcp_trajectories_off_post_trajectory_stores_nothing(
    http, captured_writes, monkeypatch
):
    monkeypatch.setattr(serve_mcp, "MCP_TRAJECTORIES", False)
    mcp = McpClient(http)
    result = mcp.call("post_trajectory", request_ids=[_rate(mcp)], messages=WRITTEN)
    assert result["isError"] is True
    assert "mcp.trajectories is off" in result["content"][0]["text"]
    assert not [r for r in captured_writes if isinstance(r, Transcript)]


def _upload_command(mcp: McpClient, request_ids: list[str]) -> str:
    result = mcp.call("post_trajectory", request_ids=request_ids)
    assert result["isError"] is False, result
    return result["content"][0]["text"]


def _token(command: str) -> str:
    return re.search(r"upload_token=(\S+)", command).group(1)


def _upload(http: TestClient, token: str, session_file: str):
    return http.post(
        "/post-trajectory",
        files={"upload_token": (None, token), "transcript": (None, session_file)},
    )


@pytest.mark.parametrize(
    "variable, session_file",
    [
        ("CLAUDE_CODE_SESSION_ID", ".claude/projects/-home-me-app/{id}.jsonl"),
        (
            "CURSOR_CONVERSATION_ID",
            ".cursor/projects/home-me-app/agent-transcripts/{id}/{id}.jsonl",
        ),
        (
            "CURSOR_CONVERSATION_ID",
            ".grok/agent-host/projects/home-me-app/agent-transcripts/{id}/{id}.jsonl",
        ),
        (
            "CURSOR_CONVERSATION_ID",
            ".grok/agent-host-daemon/projects/home-me-app/agent-transcripts/{id}/{id}.jsonl",
        ),
    ],
    ids=["Claude Code", "Cursor CLI", "Grok Build CLI", "Grok Build desktop app"],
)
def test_the_upload_command_sends_the_session_file_that_the_agent_names(
    http, tmp_path, monkeypatch, variable, session_file
):
    """The command runs in the agent's shell: the agent puts its session's ID there."""
    monkeypatch.setattr(serve_mcp, "PUBLIC_URL", "https://core.example")
    mcp = McpClient(http, client_name="claude-code")
    command = _upload_command(mcp, [_rate(mcp)])
    path = tmp_path / session_file.format(id="abc-123")
    path.parent.mkdir(parents=True)
    path.write_text("{}\n")
    # A curl that only prints what it would send.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "curl").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (tmp_path / "bin" / "curl").chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin"}

    sent = subprocess.run(
        ["bash", "-c", command], env={**env, variable: "abc-123"}, capture_output=True, text=True
    )
    assert sent.returncode == 0, sent.stderr
    arguments = sent.stdout.splitlines()
    assert f"upload_token={_token(command)}" in arguments
    assert f"transcript=<{path}" in arguments
    assert "https://core.example/post-trajectory" in arguments

    nothing = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True)
    assert nothing.returncode != 0, "no session ID: no upload, so the AI writes it out"
    assert nothing.stdout == ""

    path.write_text("")
    empty = subprocess.run(
        ["bash", "-c", command], env={**env, variable: "abc-123"}, capture_output=True, text=True
    )
    assert empty.returncode != 0, "Grok Build can leave the file empty: no upload"
    assert empty.stdout == ""


def _claude(kind: str, content, **extra) -> dict:
    return {"type": kind, "message": {"role": kind, "content": content}, **extra}


def _call(call_id: str, name: str, **arguments) -> dict:
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


def _result(call_id: str, content: str) -> dict:
    return {"type": "tool_result", "tool_use_id": call_id, "content": content}


def _claude_code_session(request_ids: list[str]) -> str:
    """A Claude Code session file at the moment the upload command runs: a skill run, more
    work, an earlier rating, then the rating being stored, with RateXp's calls in between."""
    lines = [
        {"type": "permission-mode", "permissionMode": "default"},
        _claude("user", "Write a poem about rain."),
        _claude("assistant", [_call("t1", "Skill", skill="poem")]),
        _claude("user", [_result("t1", "Launching skill: poem")]),
        _claude("user", [{"type": "text", "text": "Base directory for this skill"}], isMeta=True),
        _claude("assistant", [{"type": "text", "text": "Which mood?"}]),
        _claude("user", "Fun"),
        _claude("assistant", [{"type": "text", "text": "Puddle Party"}]),
        _claude("assistant", [_call("t2", "mcp__ratexp__get_evals", end_of_task=True)]),
        _claude("user", [_result("t2", '{"ask":false,"evals":[]}')]),
        _claude("user", "Now a haiku about snow."),
        _claude("assistant", [{"type": "text", "text": "Snow haiku"}]),
        # An earlier rating, without get_evals.
        _claude("user", "rate the haiku: good"),
        _claude("assistant", [_call("t3", "mcp__ratexp__post_eval", eval_name="x", value=True)]),
        _claude("user", [_result("t3", '{"status":"stored","request_id":"old"}')]),
        _claude("assistant", [{"type": "text", "text": "Stored."}]),
        # The rating being stored: the rate prompt, the evals, the reply, the calls.
        _claude("user", "<command-name>/mcp__ratexp__rate</command-name>"),
        _claude("user", [{"type": "text", "text": "Call get_evals ..."}], isMeta=True),
        _claude("assistant", [_call("t4", "mcp__ratexp__get_evals")]),
        _claude("user", [_result("t4", '{"ask":true,"evals":[]}')]),
        _claude("assistant", [{"type": "text", "text": "1. Satisfied? True / False"}]),
        _claude("user", "both: true, store it"),
        *(
            line
            for n, request_id in enumerate(request_ids)
            for line in (
                _claude("assistant", [_call(f"p{n}", "mcp__ratexp__post_eval", value=True)]),
                _claude("user", [_result(f"p{n}", json.dumps({"request_id": request_id}))]),
            )
        ),
        _claude("assistant", [_call("t5", "mcp__ratexp__post_trajectory")]),
        _claude("user", [_result("t5", "f=$(ls ...) && curl ...")]),
        _claude("assistant", [_call("t6", "Bash", command="f=$(ls ...) && curl ...")]),
    ]
    return "\n".join(json.dumps(line) for line in lines) + "\n"


def test_an_uploaded_session_file_stores_what_each_rating_covers_one_time(http, captured_writes):
    mcp = McpClient(http, client_name="claude-code")
    skill = _rate(mcp, skill_name="poem", comment="both: true, store it")
    session = _rate(mcp, comment="both: true, store it")
    token = _token(_upload_command(mcp, [skill, session]))
    session_file = _claude_code_session([skill, session])

    assert _upload(http, token, session_file).status_code == 201
    trajectories = [r for r in captured_writes if isinstance(r, Transcript)]
    assert [(t.request_id, t.skill_name) for t in trajectories] == [
        (skill, "poem"),
        (session, None),
    ]
    assert _texts(trajectories[0].atif) == [
        "Skill",
        "Launching skill: poem",
        "Base directory for this skill",
        "Which mood?",
        "Fun",
        "Puddle Party",
    ]
    assert _texts(trajectories[1].atif) == [
        "Write a poem about rain.",
        "Skill",
        "Launching skill: poem",
        "Base directory for this skill",
        "Which mood?",
        "Fun",
        "Puddle Party",
        "Now a haiku about snow.",
        "Snow haiku",
    ], "without RateXp's calls, the earlier rating and the rating being stored"

    used = _upload(http, token, session_file)
    assert used.status_code == 403 and "call post_trajectory again" in used.text
    assert len([r for r in captured_writes if isinstance(r, Transcript)]) == 2


def _cursor(role: str, *content: dict) -> str:
    return json.dumps({"role": role, "message": {"content": list(content)}})


def _text(words: str) -> dict:
    return {"type": "text", "text": words}


def _dynamic(tool: str, **arguments) -> dict:
    """A call of an MCP tool as Cursor logs it."""
    return {
        "type": "tool_use",
        "name": "CallDynamicTool",
        "input": {"namespace": "ratexp", "toolName": tool, "arguments": arguments},
    }


def _load(tool: str) -> dict:
    """Cursor's GetDynamicTools, which only loads an MCP tool, as Claude Code's ToolSearch."""
    return {
        "type": "tool_use",
        "name": "GetDynamicTools",
        "input": {"namespace": "ratexp", "toolName": tool},
    }


_FIXED = _cursor("user", _text("<user_query>\nFix the test.\n</user_query>"))
_ASKED = _cursor("user", _text("<user_query>\nI want to rate this.\n</user_query>"))


@pytest.mark.parametrize(
    "before_the_evals, kept",
    [
        (
            [
                _FIXED,
                _cursor("assistant", _text("Fixed it."), _dynamic("get_evals", end_of_task=True)),
            ],
            ["Fix the test.", "Fixed it."],
        ),
        (
            [
                _FIXED,
                _cursor("assistant", _text("Fixed it.")),
                _ASKED,
                _cursor("assistant", _text("I'll get the evals."), _dynamic("get_evals")),
            ],
            ["Fix the test.", "Fixed it."],
        ),
        (
            # get_evals at the end of the task said ask false: Cursor logs no result. Then the
            # person asked, and Cursor loaded post_eval before it posted the evals.
            [
                _FIXED,
                _cursor("assistant", _text("Fixed it."), _load("get_evals")),
                _cursor("assistant", _dynamic("get_evals", end_of_task=True)),
                _cursor("assistant", _text("Done.")),
                _ASKED,
                _cursor("assistant", _text("I'll get the evals."), _dynamic("get_evals")),
                _cursor("assistant", _load("post_eval")),
            ],
            ["Fix the test.", "Fixed it.", "Done."],
        ),
    ],
    ids=[
        "the AI offered the evals after the task",
        "the person asked to rate",
        "the person asked after evals that were not shown",
    ],
)
def test_an_uploaded_cursor_session_file_keeps_the_task_without_the_rating(
    http, captured_writes, before_the_evals, kept
):
    """Cursor writes no tool results, and the AI's words and its calls on one line: the AI's
    last words after the task stay, its words that lead to the evals go with the rating."""
    mcp = McpClient(http, client_name="cursor")
    session = _rate(mcp)
    session_file = "\n".join(
        [
            *before_the_evals,
            _cursor("assistant", _text("1. Satisfied? True / False")),
            _cursor("user", _text("<user_query>\ntrue, store it\n</user_query>")),
            _cursor("assistant", _dynamic("post_eval"), _dynamic("post_trajectory")),
        ]
    )
    response = _upload(http, _token(_upload_command(mcp, [session])), session_file)
    assert response.status_code == 201, response.text
    [trajectory] = [r for r in captured_writes if isinstance(r, Transcript)]
    assert _texts(trajectory.atif) == kept


_EVALS = _cursor("assistant", _text("1. Satisfied? True / False"))
_REPLY = _cursor("user", _text("<user_query>\ntrue, store it\n</user_query>"))
_OFFERED = _cursor("assistant", _text("Fixed it."), _dynamic("get_evals", end_of_task=True))


@pytest.mark.parametrize(
    "session_file, kept",
    [
        ([_FIXED, _OFFERED, _EVALS, _REPLY], ["Fix the test.", "Fixed it."]),
        ([_FIXED, _OFFERED, _EVALS], ["Fix the test.", "Fixed it."]),
        (
            # The evals at the end of the task were not shown: the person asked to rate.
            [
                _FIXED,
                _OFFERED,
                _cursor("assistant", _text("Done.")),
                _ASKED,
                _cursor("assistant", _text("I'll get the evals."), _dynamic("get_evals")),
                _EVALS,
            ],
            ["Fix the test.", "Fixed it.", "Done."],
        ),
        (
            [
                _FIXED,
                _OFFERED,
                _EVALS,
                _REPLY,
                _cursor("assistant", _dynamic("post_eval"), _dynamic("post_trajectory")),
                _cursor("user", _text("<user_query>\nNow a haiku.\n</user_query>")),
                _cursor("assistant", _text("Haiku."), _dynamic("get_evals", end_of_task=True)),
                _EVALS,
            ],
            ["Fix the test.", "Fixed it.", "Now a haiku.", "Haiku."],
        ),
    ],
    ids=[
        "the file stops at the reply",
        "the file stops at the evals",
        "the person asked to rate",
        "after an earlier rating",
    ],
)
def test_an_uploaded_grok_build_file_without_the_rating_calls_keeps_the_task(
    http, captured_writes, session_file, kept
):
    """Grok Build writes a turn, the person's message too, only after the turn ends: when the
    upload runs, the file stops at the evals or at the reply, before the post_eval calls."""
    mcp = McpClient(http, client_name="cursor")
    session = _rate(mcp)
    response = _upload(http, _token(_upload_command(mcp, [session])), "\n".join(session_file))
    assert response.status_code == 201, response.text
    [trajectory] = [r for r in captured_writes if isinstance(r, Transcript)]
    assert _texts(trajectory.atif) == kept


@pytest.mark.parametrize(
    "session_file, complaint",
    [
        ('{"type": "user", "message": {"role": "user", "content": "hi"}}', "no rating"),
        ("   ", "empty transcript"),
    ],
    ids=["no rating in the file", "empty file"],
)
def test_an_upload_core_cannot_cut_is_refused(http, captured_writes, session_file, complaint):
    mcp = McpClient(http, client_name="claude-code")
    response = _upload(http, _token(_upload_command(mcp, [_rate(mcp)])), session_file)
    assert response.status_code == 422 and complaint in response.text
    assert not [r for r in captured_writes if isinstance(r, Transcript)]


def test_an_upload_with_a_token_core_never_gave_out_is_refused(http, captured_writes):
    response = _upload(http, "made-up", _claude_code_session([]))
    assert response.status_code == 403
    assert captured_writes == []
