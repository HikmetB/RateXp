"""Reading the eval values out of a person's reply with the AI model: the answer to each eval
on offer, and a masked reply for the model.

No model is reached: the HTTP call and the token are replaced where a test needs the model.
"""

from __future__ import annotations

import io
import json

import pytest
from load_config import Eval
from modules.ai_model_call import call_ai_model
from modules.eval_parsing import parse_eval_values as eval_parsing
from modules.eval_parsing.parse_eval_values import NOT_ANSWERED, parse_eval_values

ON_OFFER = {
    "human-satisfaction": Eval(
        "Overall, are you satisfied and did it meet your expectations?",
        "True",
        "I'm satisfied; it met my expectations.",
        "False",
        "I'm not satisfied; it fell short of my expectations.",
    ),
    "human-task-success": Eval(
        "Did the agent actually solve what I wanted?",
        "True",
        "It did what I wanted.",
        "False",
        "It missed what I wanted.",
    ),
}


@pytest.fixture
def model(monkeypatch) -> dict:
    """Switch the AI model on against a fake; return what it was sent and will answer."""
    sent: dict = {
        "answer": {
            "is_rating": True,
            "answers": {"human-satisfaction": "True", "human-task-success": NOT_ANSWERED},
        }
    }

    def fake_urlopen(request, timeout):
        sent["request"] = request
        if "error" in sent:
            raise sent["error"]
        reply = {"choices": [{"message": {"content": json.dumps(sent["answer"])}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(call_ai_model, "MODEL_ENDPOINT", "https://aoai.example/")
    monkeypatch.setattr(call_ai_model, "_bearer_token", lambda: "tok")
    monkeypatch.setattr(call_ai_model.urllib.request, "urlopen", fake_urlopen)
    return sent


def _body(model) -> dict:
    return json.loads(model["request"].data)


def test_the_model_reads_the_reply_against_every_eval_on_offer(model):
    parse_eval_values("satisfied yes", ON_OFFER)
    body = _body(model)
    instructions = body["messages"][0]["content"]
    for name, survey in ON_OFFER.items():
        assert name in instructions and survey.text in instructions
        assert survey.good_description in instructions and survey.bad_description in instructions
    assert body["messages"][1]["content"] == "satisfied yes"
    schema = body["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert set(schema["schema"]["properties"]) == {"is_rating", "answers"}
    answers = schema["schema"]["properties"]["answers"]
    assert answers["required"] == list(ON_OFFER)
    assert answers["properties"]["human-task-success"]["enum"] == ["True", "False", NOT_ANSWERED]


def test_the_model_gets_the_prompt_from_config_yaml_with_the_evals_after_it(model, monkeypatch):
    """An admin may rewrite the prompt in config.yaml sdk.reply_prompt."""
    monkeypatch.setattr(eval_parsing, "SDK_REPLY_PROMPT", "Lies die Antwort. Die Evals:")
    parse_eval_values("ja", ON_OFFER)
    lines = _body(model)["messages"][0]["content"].split("\n")
    assert lines[0] == "Lies die Antwort. Die Evals:"
    assert [line.split(":")[0] for line in lines[1:]] == [f"- {name}" for name in ON_OFFER]


def test_each_answered_eval_maps_to_true_or_false_and_the_rest_drop_out(model):
    model["answer"]["answers"] = {"human-satisfaction": "True", "human-task-success": "False"}
    assert parse_eval_values("yes and no", ON_OFFER) == {
        "human-satisfaction": True,
        "human-task-success": False,
    }
    model["answer"]["answers"] = {"human-satisfaction": NOT_ANSWERED, "human-task-success": "True"}
    assert parse_eval_values("solved it", ON_OFFER) == {"human-task-success": True}


def test_an_eval_text_with_subject_reads_it_in_the_prompt(model):
    """The hooks fill {subject} with the session or the skill; the evals the agent posts are
    about its run."""
    survey = Eval("Did {subject} help?", "Yes", "It helped.", "No", "It did not help.")
    model["answer"]["answers"] = {"helped": "Yes"}
    parse_eval_values("yes", {"helped": survey})
    assert "Did it help?" in _body(model)["messages"][0]["content"]


@pytest.mark.parametrize(
    "answer",
    [
        {"is_rating": False, "answers": {"human-satisfaction": NOT_ANSWERED}},
        # is_rating, but no eval answered: still no eval value.
        {
            "is_rating": True,
            "answers": {"human-satisfaction": NOT_ANSWERED, "human-task-success": NOT_ANSWERED},
        },
        # An answer, but the model says the reply is no rating: fail-closed.
        {"is_rating": False, "answers": {"human-satisfaction": "True"}},
    ],
)
def test_a_reply_that_answers_no_eval_has_no_eval_values(model, answer):
    model["answer"] = {
        **answer,
        "answers": {**dict.fromkeys(ON_OFFER, NOT_ANSWERED), **answer["answers"]},
    }
    assert parse_eval_values("what about the tests?", ON_OFFER) == {}


def test_an_answer_off_the_labels_raises(model):
    model["answer"]["answers"] = {"human-satisfaction": "Maybe", "human-task-success": NOT_ANSWERED}
    with pytest.raises(ValueError, match="off the labels"):
        parse_eval_values("maybe", ON_OFFER)


def test_the_model_reads_the_reply_masked(model, monkeypatch):
    monkeypatch.setattr(eval_parsing, "redact_text", lambda text: text.replace("Ann", "<PERSON>"))
    parse_eval_values("yes, Ann loved it", ON_OFFER)
    assert _body(model)["messages"][1]["content"] == "yes, <PERSON> loved it"


def test_a_failing_mask_raises_and_sends_nothing(model, monkeypatch):
    def boom(_text):
        raise RuntimeError("redaction down")

    monkeypatch.setattr(eval_parsing, "redact_text", boom)
    with pytest.raises(RuntimeError):
        parse_eval_values("yes", ON_OFFER)
    assert "request" not in model


def test_an_empty_reply_has_no_eval_values_and_reaches_no_model(model):
    assert parse_eval_values("   ", ON_OFFER) == {}
    assert "request" not in model


def test_a_failing_model_raises_so_core_can_say_so(model):
    model["error"] = TimeoutError("read timed out")
    with pytest.raises(TimeoutError):
        parse_eval_values("yes, loved it", ON_OFFER)
