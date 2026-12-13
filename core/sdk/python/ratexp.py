"""RateXp SDK: qualify your agent with human evals, asked where the run happened.

Install it with pip, or put ratexp in requirements.txt:

    pip install ratexp

Or download this one file from your RateXp core, with the address of that core inside:

    curl -fsSL https://ratexp-core.azurewebsites.net/get-python-sdk -o ratexp.py

At the end of a run, your agent asks its own question where the person is (the chat, the pull
request, the Jira ticket), built from the evals of core. The person answers any of the evals in
their own words. Then your agent reads the eval values out of the reply, posts each one, and
posts the run's messages when the person allowed it:

    from ratexp import RateXp

    rx = RateXp(agent="pr-review-agent")
    evals = rx.get_evals()["evals"]
    post_comment("\n".join(f"{e['question']} {e['good_label']} / {e['bad_label']}" for e in evals))
    ...  # the person replies, for example "satisfied yes, great review"
    for eval_name, value in rx.parse_eval_values(reply_text).items():
        request_id = rx.post_eval(eval_name, value, session_id="pr-42", comment=reply_text)
        if person_allowed_sharing:
            rx.post_trajectory(messages, session_id="pr-42", request_id=request_id,
                               eval_name=eval_name, value=value, comment=reply_text)

The SDK talks to the hosted core, or to the core in the RATEXP_URL environment variable, or
to the core_url you give RateXp. Python 3.9 or later, standard library only. The guide:
https://ratexp-core.azurewebsites.net/guide/docs/sdk/
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid

__version__ = "0.2.0"

# The core to talk to when neither core_url nor RATEXP_URL names one: the hosted core. A
# download from a core holds that core's address here instead.
CORE_URL = "https://ratexp-core.azurewebsites.net"


class RateXpError(Exception):
    """RateXp core did not take a request. status is core's HTTP status, or 0 when core did
    not answer."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"RateXp core answered {status}: {detail}")
        self.status = status
        self.detail = detail


class RateXp:
    """Calls core's API for one agent, named by `agent` on the dashboard. Each call has the
    name of its core endpoint."""

    def __init__(
        self, agent: str, core_url: str | None = None, timeout_seconds: float = 30
    ) -> None:
        self.agent = agent
        self.core_url = (core_url or os.environ.get("RATEXP_URL") or CORE_URL).rstrip("/")
        self.timeout_seconds = timeout_seconds

    def get_evals(self) -> dict:
        """The evals of core: {"default_eval": <name>, "evals": [{"name", "question",
        "good_label", "good_description", "bad_label", "bad_description"}, ...]}. One HTTP
        call."""
        return self._call("GET", "/get-evals")

    def parse_eval_values(self, reply: str, evals: list[str] | None = None) -> dict[str, bool]:
        """The eval values in the person's reply: each answered eval, True for its good answer
        and False for its bad one; empty when the reply answers no eval. `evals` names the
        evals your question offered; None means every eval of core. core stores nothing. One
        HTTP call."""
        body: dict = {"reply": reply}
        if evals:
            body["evals"] = list(evals)
        return self._call("POST", "/parse-eval-values", body)["eval_values"]

    def post_eval(
        self,
        eval_name: str,
        value: bool,
        *,
        session_id: str,
        comment: str | None = None,
        skill_name: str | None = None,
    ) -> str:
        """Store the person's answer to one eval: True for its good answer, False for its bad
        one. Returns the new request_id of the rating; give it to post_trajectory. One HTTP
        call."""
        request_id = str(uuid.uuid4())
        body = {**self._run_fields(session_id, skill_name), "request_id": request_id}
        self._call("POST", "/post-eval", {**body, **_rated(eval_name, value, comment)})
        return request_id

    def post_trajectory(
        self,
        messages: list,
        *,
        session_id: str,
        request_id: str,
        eval_name: str,
        value: bool,
        comment: str | None = None,
        skill_name: str | None = None,
    ) -> None:
        """Store your agent's messages for the rating that post_eval returned `request_id` for;
        give the same eval_name, value and comment, which core labels the messages with. Call
        it only when the person allowed it. One HTTP call."""
        body = {**self._run_fields(session_id, skill_name), "request_id": request_id}
        self._call(
            "POST",
            "/post-trajectory",
            {**body, **_rated(eval_name, value, comment), "messages": messages},
        )

    def _run_fields(self, session_id: str, skill_name: str | None) -> dict:
        fields = {"agent": self.agent, "session_id": session_id}
        if skill_name:
            fields["skill_name"] = skill_name
        return fields

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        headers = {} if data is None else {"Content-Type": "application/json"}
        request = urllib.request.Request(
            self.core_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as e:
            raise RateXpError(e.code, e.read().decode("utf-8", "replace")) from e
        except OSError as e:  # no connection, or no answer in time
            raise RateXpError(0, str(e)) from e


def _rated(eval_name: str, value: bool, comment: str | None) -> dict:
    # The messages carry the rating too: core labels them with it.
    return {"eval_name": eval_name, "score": 1 if value else 2, "comment": comment}
