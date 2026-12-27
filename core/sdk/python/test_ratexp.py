"""Run the shared SDK cases (../base/sdk_cases.json) against ratexp.py, and check what the
pip package carries: the core address it talks to, its version and its license.

Each case talks to a fake core on a local port, so the SDK's real HTTP code runs.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import ratexp
from ratexp import RateXp, RateXpError

HERE = Path(__file__).resolve().parent
SHARED = json.loads((HERE.parent / "base" / "sdk_cases.json").read_text("utf-8"))
HOSTED_CORE_URL_LINE = 'CORE_URL = "https://ratexp-core.westeurope.cloudapp.azure.com"'


def _fake_core(answers: list[dict], requests: list[dict]) -> ThreadingHTTPServer:
    """A core on a free local port that answers `answers` in order and records each request."""
    pending = list(answers)

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            request = {"method": self.command, "path": self.path}
            if length:
                request["body"] = json.loads(self.rfile.read(length))
            requests.append(request)
            answer = pending.pop(0)
            payload = json.dumps(answer["body"]).encode()
            self.send_response(answer["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _answer

        def log_message(self, *_args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    # A short poll, so shutdown() after each case returns at once.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    return server


def _take_out_post_eval_request_ids(requests: list[dict]) -> list[str]:
    """Take the request_id out of each /post-eval body, after checking that each is a new
    one; return them in order. A /post-trajectory body keeps the request_id it was given."""
    taken = []
    for request in requests:
        if request["path"] == "/post-eval":
            request_id = request["body"].pop("request_id", None)
            assert isinstance(request_id, str) and request_id
            taken.append(request_id)
    assert len(set(taken)) == len(taken)
    return taken


@pytest.mark.parametrize("case", SHARED["cases"], ids=[case["name"] for case in SHARED["cases"]])
def test_shared_case(case):
    requests: list[dict] = []
    server = _fake_core(case["core_answers"], requests)
    try:
        rx = RateXp(agent=SHARED["agent"], core_url=f"http://127.0.0.1:{server.server_port}")
        call = getattr(rx, case["call"])
        if "expected_error" in case:
            with pytest.raises(RateXpError) as error:
                call(**case["args"])
            assert error.value.status == case["expected_error"]["status"]
            result = None
        else:
            result = call(**case["args"])
    finally:
        server.shutdown()
        server.server_close()
    request_ids = _take_out_post_eval_request_ids(requests)
    assert requests == case["expected_requests"]
    if case["call"] == "post_eval":
        assert result == request_ids[0]
    elif "expected_error" not in case:
        assert result == case["expected_result"]


def test_no_core_answering_raises_a_rate_xp_error_with_status_0():
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = server.server_port
    server.server_close()  # nothing listens on the port now
    with pytest.raises(RateXpError) as error:
        RateXp(agent="pr-review-agent", core_url=f"http://127.0.0.1:{port}").get_evals()
    assert error.value.status == 0


def test_the_file_holds_the_hosted_core_address_once():
    """pip ships this default; core puts its own address in its place for a download."""
    text = (HERE / "ratexp.py").read_text("utf-8")
    assert text.count('"https://ratexp-core.westeurope.cloudapp.azure.com"') == 1
    assert HOSTED_CORE_URL_LINE in text


def test_core_url_wins_over_ratexp_url_which_wins_over_the_hosted_core(monkeypatch):
    monkeypatch.delenv("RATEXP_URL", raising=False)
    assert RateXp(agent="bot").core_url == "https://ratexp-core.westeurope.cloudapp.azure.com"
    monkeypatch.setenv("RATEXP_URL", "https://my-core.example/")
    assert RateXp(agent="bot").core_url == "https://my-core.example"
    assert RateXp(agent="bot", core_url="http://127.0.0.1:9").core_url == "http://127.0.0.1:9"


def test_the_python_and_typescript_packages_share_one_version():
    """One tag releases both: sdk-v<version>."""
    package = json.loads((HERE.parent / "typescript" / "package.json").read_text("utf-8"))
    assert ratexp.__version__ == package["version"]


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_each_package_ships_the_repos_license_unchanged(language):
    license_text = (HERE.parent.parent.parent / "LICENSE").read_text("utf-8")
    assert (HERE.parent / language / "LICENSE").read_text("utf-8") == license_text
