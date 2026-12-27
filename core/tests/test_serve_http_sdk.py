"""The HTTP surface of the RateXp SDK: the served files, GET /get-evals, POST
/parse-eval-values and POST /post-trajectory with a message list.

`client`, `captured_writes` and `no_destination_accepts` come from conftest.py.
"""

from __future__ import annotations

import pytest
from api import serve_http
from api.record_schemas import Transcript
from load_config import DEFAULT_SURVEY_EVAL, EVALS

SDK_FILES = ("/get-python-sdk", "/get-typescript-sdk")
RUN = {"agent": "pr-review-agent", "session_id": "pr-42", "request_id": "req-1"}
MESSAGES = [
    {"role": "user", "content": "Review PR #42"},
    {"role": "assistant", "content": "1 issue: SQL injection."},
]


@pytest.mark.parametrize("path", SDK_FILES)
def test_every_downloaded_sdk_file_talks_to_this_core(client, path, monkeypatch):
    # A download works as soon as it is saved, with nothing to configure.
    monkeypatch.setattr(serve_http, "PUBLIC_URL", "https://my-core.example")
    response = client.get(path)
    assert response.status_code == 200
    assert 'https://ratexp-core.westeurope.cloudapp.azure.com"' not in response.text
    assert ' = "https://my-core.example"' in response.text


def test_only_the_sdk_files_themselves_are_served(client):
    for path in ("python/test_ratexp.py", "python/pyproject.toml", "base/sdk_cases.json"):
        assert client.get(f"/sdk/{path}").status_code == 404


def test_the_evals_are_listed_with_the_default_and_what_each_answer_means(client):
    body = client.get("/get-evals").json()
    assert body["default_eval"] == DEFAULT_SURVEY_EVAL
    assert body["evals"] == [{"name": name, **survey._asdict()} for name, survey in EVALS.items()]


@pytest.fixture
def reader(monkeypatch) -> dict:
    """Switch reply reading on against a fake reader; return what it was given and returns."""
    seen: dict = {"returns": {"human-satisfaction": True, "human-task-success": False}}

    def fake_read(reply, evals):
        seen["reply"], seen["evals"] = reply, evals
        if "error" in seen:
            raise seen["error"]
        return seen["returns"]

    monkeypatch.setattr(serve_http.eval_parsing, "is_eval_parsing_on", lambda: True)
    monkeypatch.setattr(serve_http.eval_parsing, "parse_eval_values", fake_read)
    return seen


def test_the_eval_values_of_a_reply_come_back_and_nothing_is_stored(
    client, captured_writes, reader
):
    reply = "satisfied yes, solved no, it missed the null check"
    response = client.post("/parse-eval-values", json={"reply": reply})
    assert response.status_code == 200
    assert response.json() == {
        "eval_values": {"human-satisfaction": True, "human-task-success": False}
    }
    assert reader["reply"] == reply
    assert captured_writes == []


def test_the_reply_is_read_against_the_named_evals_or_every_eval(client, reader):
    client.post("/parse-eval-values", json={"evals": ["human-time-saved"], "reply": "yes"})
    assert list(reader["evals"]) == ["human-time-saved"]
    client.post("/parse-eval-values", json={"reply": "yes"})
    assert list(reader["evals"])[0] == DEFAULT_SURVEY_EVAL
    assert sorted(reader["evals"]) == sorted(EVALS)


def test_a_reply_that_answers_no_eval_has_no_eval_values(client, reader):
    reader["returns"] = {}
    response = client.post("/parse-eval-values", json={"reply": "what about the tests?"})
    assert response.status_code == 200
    assert response.json() == {"eval_values": {}}


def test_without_the_ai_model_a_reply_answers_503(client):
    # conftest.py switches the AI model off.
    response = client.post("/parse-eval-values", json={"reply": "True"})
    assert response.status_code == 503
    assert "cannot read replies" in response.text


def test_with_sdk_switched_off_a_reply_answers_503_even_with_the_ai_model_on(client, monkeypatch):
    from modules.ai_model_call import call_ai_model
    from modules.eval_parsing import parse_eval_values as eval_parsing

    monkeypatch.setattr(call_ai_model, "MODEL_ENDPOINT", "https://aoai.example/")
    monkeypatch.setattr(eval_parsing, "SDK_ENABLED", False)
    response = client.post("/parse-eval-values", json={"reply": "True"})
    assert response.status_code == 503
    assert "sdk.enabled" in response.text


def test_a_reply_to_an_unknown_eval_is_refused_with_the_known_ones(client, reader):
    response = client.post("/parse-eval-values", json={"evals": ["nope"], "reply": "True"})
    assert response.status_code == 422
    assert "nope" in response.text and "human-task-success" in response.text
    assert "reply" not in reader


def test_a_body_without_a_reply_is_refused(client, reader):
    response = client.post("/parse-eval-values", json={"evals": ["human-satisfaction"]})
    assert response.status_code == 422
    assert "reply" not in reader


def test_a_model_that_cannot_read_the_reply_answers_502(client, reader):
    reader["error"] = TimeoutError("model too slow")
    response = client.post("/parse-eval-values", json={"reply": "yes, loved it"})
    assert response.status_code == 502


def test_a_message_list_is_stored_as_atif(client, captured_writes):
    response = client.post(
        "/post-trajectory",
        json={
            **RUN,
            "agent": "pr-review-agent gpt-5",
            "eval_name": "human-satisfaction",
            "messages": MESSAGES,
        },
    )
    assert response.status_code == 201
    [record] = captured_writes
    assert isinstance(record, Transcript)
    assert record.atif["session_id"] == "pr-42"
    assert record.atif["agent"] == {"name": "pr-review-agent", "model_name": "gpt-5"}
    assert [step["source"] for step in record.atif["steps"]] == ["user", "agent"]


@pytest.mark.parametrize("messages", [[], [{"role": "model", "parts": []}], "Review PR #42"])
def test_a_message_list_core_cannot_read_is_refused(client, captured_writes, messages):
    response = client.post("/post-trajectory", json={**RUN, "messages": messages})
    assert response.status_code == 422
    assert captured_writes == []
