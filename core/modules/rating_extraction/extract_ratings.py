"""Take the eval values out of a person's answer in their own words: good, bad or no answer
for each eval (POST /parse-eval-values).

An agent that uses the RateXp SDK asks its own question where the person already is - a
chat, a pull request, a Jira ticket - and passes the person's reply on with the SDK (see
core/sdk/). The person answers any of the evals in their own words and any language. The AI
model (modules/ai_model_call/call_ai_model.py) takes the eval values out of every reply, in
one call that returns a fixed shape. Nothing is stored here.

The model's instructions are config.yaml ``sdk.reply_prompt``, with one line per eval on
offer added here. The schema the answer is held to stays here. Like labeling, the model
reads the reply PII-masked.
"""

from __future__ import annotations

from load_config import (
    MODEL_MAX_INPUT_CHARS,
    NOT_ANSWERED,
    SDK_ENABLED,
    SDK_REPLY_PROMPT,
    Eval,
)
from modules.ai_model_call.call_ai_model import call_ai_model, is_ai_model_on
from modules.redaction.redact_trajectory import redact_text


def is_rating_extraction_on() -> bool:
    """True when config.yaml sdk.enabled is on and the AI model's endpoint is set."""
    return bool(SDK_ENABLED and is_ai_model_on())


def _question(survey: Eval) -> str:
    # The hooks put the session or the skill in place of {subject}; the agent's own question
    # is about its run, so "it", as in the plugin's rating panel.
    return survey.question.replace("{subject}", "it")


def _instructions(evals: dict[str, Eval]) -> str:
    lines = [
        f"- {name}: {_question(s)} {s.good_label} means: {s.good_description} "
        f"{s.bad_label} means: {s.bad_description}"
        for name, s in evals.items()
    ]
    return "\n".join([SDK_REPLY_PROMPT, *lines])


def _schema(evals: dict[str, Eval]) -> dict:
    labels = {name: [s.good_label, s.bad_label, NOT_ANSWERED] for name, s in evals.items()}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["is_rating", "answers"],
        "properties": {
            "is_rating": {"type": "boolean"},
            "answers": {
                "type": "object",
                "additionalProperties": False,
                "required": list(labels),
                "properties": {
                    name: {"type": "string", "enum": values} for name, values in labels.items()
                },
            },
        },
    }


def extract_ratings(reply: str, evals: dict[str, Eval]) -> dict[str, bool]:
    """The eval values in `reply`: each answered eval on offer, True for its good label and
    False for its bad one; empty when the reply answers none.

    Costs one AI model call, plus masking the reply; raises when either fails, or when
    the model answers off the labels.
    """
    reply = reply.strip()
    if not reply:
        return {}
    answer = call_ai_model(
        _instructions(evals),
        redact_text(reply[:MODEL_MAX_INPUT_CHARS]),
        "rating_reply",
        _schema(evals),
    )
    answers: dict[str, bool] = {}
    for name, survey in evals.items():
        picked = answer["answers"][name]
        # The schema already holds the model to the labels; this catches it if it didn't.
        if picked not in (survey.good_label, survey.bad_label, NOT_ANSWERED):
            raise ValueError(f"answer for {name} is off the labels: {picked!r}")
        if picked != NOT_ANSWERED:
            answers[name] = picked == survey.good_label
    return answers if answer["is_rating"] is True else {}
