# ratexp: the RateXp SDK for Python

<!-- quick-start:start: copied from the root README.md by ../base/copy_readme_quick_start.py; edit it there -->
A developer builds their own agent or agentic app, for example, a chatbot, a pull request
review agent, an agent that summarizes Jira tickets, etc. The developer bundles their agent
with the RateXp SDK. At the end of a run, the agent asks its users the human evals where the
run happened, and the users answer in their own words.

1. **Install the SDK:** Type the command, or add the package to the dependencies of the
   agent.

   ```bash
   pip install ratexp
   ```

   **requirements.txt:**

   ```text title="requirements.txt"
   ratexp
   ```

2. **Ask for a rating at the end of a run:** Post a question about each eval where the person
   is. Then send the eval values of the reply to RateXp.

   ```python
   from ratexp import RateXp

   # The ratings go to the hosted RateXp core, for a trial.
   # For your own core, set the environment variable RATEXP_URL, or pass core_url.
   rx = RateXp(agent="pr-review-agent")

   # At the end of the run: post a question about each eval where the person is.
   evals = rx.get_evals()["evals"]
   post_comment("\n".join(f"{e['question']} {e['good_label']} / {e['bad_label']}" for e in evals))

   # When the person replies: store the value of each eval that the reply answers.
   values = rx.parse_eval_values(reply_text)
   if not values:
       ...  # The reply answers no eval: handle the reply as usual.
   for eval_name, value in values.items():
       request_id = rx.post_eval(eval_name, value, session_id="pr-42", comment=reply_text)
       if person_allows_sharing:  # Store the conversation only with the consent of the person.
           rx.post_trajectory(
               messages,
               session_id="pr-42",
               request_id=request_id,
               eval_name=eval_name,
               value=value,
               comment=reply_text,
           )
   ```
<!-- quick-start:end -->

- **Guide:** [SDK: qualify your agent with human evals](https://ratexp-core.azurewebsites.net/guide/docs/sdk/).
- **License:** The [RateXp Source Available License 1.0](./LICENSE). RateXp is not open
  source.
