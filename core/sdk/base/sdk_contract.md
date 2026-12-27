# The SDK contract: what every language of the RateXp SDK does

The RateXp SDK lets your own agent ask a person for a rating where the run happened: in a
chat, on a pull request, on a Jira ticket. Each language is one file that follows this
contract. pip publishes the file as the package `ratexp`, and npm as `@ratexp/ratexp`; core
also serves the same file for download. The docs page for the users of the SDK is
[docs/sdk.md](../../../docs/sdk.md).

## Files

| File | What it is |
|---|---|
| `base/sdk_contract.md` | This contract. |
| `base/sdk_cases.json` | The shared test cases. The tests of every language run each case. |
| `base/copy_readme_quick_start.py` | Copies the "Agent developers" quick start of the root `README.md` into the README of each package. |
| `python/ratexp.py` | The Python SDK, Python 3.9 or later, standard library only. |
| `python/pyproject.toml`, `python/README.md`, `python/LICENSE` | The PyPI package around `ratexp.py`. |
| `python/test_ratexp.py` | Runs the shared cases against `ratexp.py`. core's `pytest` collects it. |
| `typescript/ratexp.ts` | The TypeScript SDK, Node.js 20 or later, no dependencies. |
| `typescript/package.json`, `typescript/tsconfig.json`, `typescript/README.md`, `typescript/LICENSE` | The npm package: `npm run build` compiles `ratexp.ts` to `dist/`. |
| `typescript/ratexp.test.ts` | Runs the shared cases against `ratexp.ts` with `node --test`. |

## Rules for each language

1. **One file, no dependencies:** The file uses only what the language and its runtime ship.
2. **The core address:** The SDK talks to the address given to the constructor, else to the
   `RATEXP_URL` environment variable, else to the address in the file. The file holds the
   hosted core's address as the literal `"https://ratexp-core.westeurope.cloudapp.azure.com"` (with the
   double quotes) one time. core serves the file at `/get-<language>-sdk` and puts its own
   address in place of the literal (see `_serve_sdk_file` in `api/serve_http.py`).
3. **Names:** The class is `RateXp`. The calls are `get_evals`, `parse_eval_values`,
   `post_eval` and `post_trajectory`, in the naming style of the language (`parseEvalValues`
   in TypeScript). Each call has the name of its core endpoint. The arguments in
   `sdk_cases.json` use the Python names; each test runner maps them to the names of its
   language.
4. **One request ID for each rating:** `post_eval` makes a new random `request_id` for each
   rating and returns the `request_id`. `post_trajectory` sends the `request_id` that it gets,
   so core pairs the conversation with its rating and can drop a repeated request.
   `parse_eval_values` sends no `request_id`, because core stores nothing for it.
5. **Errors:** Any answer from core that is not 2xx, and any failed connection, raises (or
   rejects with) a `RateXpError`. `RateXpError` carries the HTTP status, or 0 when core did
   not answer.
6. **One version:** All languages have the same version number (`__version__` in
   `ratexp.py`, `version` in `package.json`). A tag `sdk-v<version>` publishes them all (see
   `.github/workflows/publish-sdk.yml`). Each package ships the repo's `LICENSE` unchanged.

## The calls

| Call | Returns | HTTP requests to core |
|---|---|---|
| `RateXp(agent, core_url=None, timeout_seconds=30)` | The client | None. |
| `get_evals()` | The default eval, and each eval with its text and its two values | `GET /get-evals`. |
| `parse_eval_values(reply, evals=None)` | The eval values in the reply: each answered eval with true for its good value and false for its bad value. Empty when the reply answers no eval. | `POST /parse-eval-values`. core stores nothing. |
| `post_eval(eval_name, value, session_id, comment=None, skill_name=None)` | The `request_id` of the rating | `POST /post-eval`, with `score` 1 for true and 2 for false. |
| `post_trajectory(messages, session_id, request_id, eval_name, value, comment=None, skill_name=None)` | Nothing | `POST /post-trajectory`. |

**Request bodies:** Each `POST` body is JSON. `/parse-eval-values` holds `reply`, and `evals`
only when given. `/post-eval` holds `agent`, `session_id`, `request_id`, `eval_name`, `score`
and `comment`, plus `skill_name` only when given. `/post-trajectory` holds the same fields as
`/post-eval`, plus `messages`: core labels the messages with the rating.

## Add a programming language

1. Copy the Python or the TypeScript file to `sdk/<language>/` and translate it.
2. Write a test runner that runs every case in `base/sdk_cases.json` against a fake
   core on a local port: the fake core answers with the case's `core_answers` in order and
   records each request. Compare the recorded requests and the result with the case.
3. Package the file for the registry of the language, with the same version and the repo's
   `LICENSE`, and publish it in `.github/workflows/publish-sdk.yml`. Add a tab for the
   language to both steps of the "Agent developers" quick start of the root `README.md`, and
   a tab for the dependency file of the language to step 1. Put
   `<!-- quick-start:start -->` and `<!-- quick-start:end -->` lines in the README of the
   package, and add the README with the two tab labels to `TARGETS` in
   `base/copy_readme_quick_start.py`.
4. Serve the file at `/get-<language>-sdk`: add a route next to `get_python_sdk` in
   `api/serve_http.py`, and a `COPY` line next to the other SDK files in `core/Dockerfile`.
5. Run the new tests in `.github/workflows/ci.yml`, and add a tab for the language in
   [docs/sdk.md](../../../docs/sdk.md).
