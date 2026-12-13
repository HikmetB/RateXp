"""The MCP server at /mcp: what an AI app without the plugin sees (the instructions, two
tools, the rate prompt), the dice of get_evals, what post_eval stores, the mcp.enabled
switch and the rate limit of each MCP session.

Each test speaks MCP's JSON-RPC over core's real HTTP stack. `captured_writes` and
`no_destination_accepts` come from conftest.py.
"""

from __future__ import annotations

import pytest
from api import serve_http, serve_mcp
from api.limit_request_rate import RateLimiter
from api.record_schemas import Feedback
from fastapi.testclient import TestClient
from load_config import DEFAULT_SURVEY_EVAL, EVALS, MCP_INSTRUCTIONS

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


def test_an_ai_app_sees_ratexp_its_instructions_two_tools_and_the_rate_prompt(http):
    mcp = McpClient(http)
    assert mcp.init["serverInfo"]["name"] == "ratexp"
    assert mcp.init["instructions"] == MCP_INSTRUCTIONS, "config.yaml mcp.instructions"
    tools = {tool["name"]: tool for tool in mcp.request("tools/list")["tools"]}
    assert set(tools) == {"get_evals", "post_eval"}
    assert set(tools["post_eval"]["inputSchema"]["properties"]) == {
        "eval_name",
        "value",
        "comment",
        "skill_name",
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
    assert record.skill_name is None and record.request_id


def test_two_posts_are_two_ratings(http, captured_writes):
    mcp = McpClient(http, client_name="claude-ai")
    mcp.call("post_eval", eval_name="human-satisfaction", value=True)
    mcp.call("post_eval", eval_name="human-task-success", value=False)
    assert [r.agent for r in captured_writes] == ["mcp:claude-ai", "mcp:claude-ai"]
    assert len({r.request_id for r in captured_writes}) == 2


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
