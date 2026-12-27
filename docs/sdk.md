# SDK: qualify your agent with human evals

- [How the SDK works](#how-the-sdk-works-ask-where-the-run-happened)
- [Quick start](#quick-start-bundle-the-sdk-with-your-agent)
- [The reply](#the-reply-any-of-the-evals-in-the-persons-own-words)
- [The messages](#the-messages-the-shapes-core-reads)
- [Errors](#errors-what-the-sdk-raises)

## How the SDK works: ask where the run happened

The RateXp SDK is for your own agent: for example, a chatbot, a pull request review agent,
an agent that summarizes Jira tickets, etc. The person who used the agent rates the whole run
in the same place where the run happened. The person does not open a new page.

The chart shows each call of the SDK and its requests to core:

```mermaid
sequenceDiagram
    participant P as Person
    participant A as Your agent
    participant S as RateXp SDK
    participant C as core
    participant D as Destinations

    Note over P,C: At the end of a run
    A->>S: get_evals()
    S->>C: GET /get-evals
    C-->>S: The evals: the text and the two labels of each eval
    S-->>A: The evals
    A->>P: Post the evals<br/>where the run happened

    Note over P,C: When the person replies
    P->>A: A reply in their own words
    A->>S: parse_eval_values(reply)
    S->>C: POST /parse-eval-values
    C->>C: Read the masked reply<br/>with the AI model
    C-->>S: The eval values
    S-->>A: The eval values, or none when<br/>the reply answers no eval

    Note over A,D: For each eval value
    A->>S: post_eval(eval_name, value,<br/>session_id, comment)
    S->>C: POST /post-eval
    C->>C: Label the rating
    C->>D: Write the rating
    S-->>A: The request ID of the rating
    opt The person allows sharing
        A->>S: post_trajectory(messages,<br/>session_id, request_id)
        S->>C: POST /post-trajectory
        C->>C: Mask the personal data,<br/>label the conversation
        C->>D: Write the conversation
    end
```

- **`RateXp(agent)`:** The name of your agent. The dashboards show the ratings under this
  name. To show the model too, add the model as the second word: `pr-review-agent gpt-5`.
- **`evals`:** Optional, in `parse_eval_values`. The names of the evals that your agent
  posted, for example `parse_eval_values(reply, ["human-satisfaction"])`. Without names, the AI
  model reads the reply for each eval of core. See
  [Available human evals](../README.md#available-human-evals-the-text-of-each-eval).
- **`session_id`:** One ID for each run, for example the number of the pull request, the ID
  of the chat or the key of the Jira ticket.
- **`skill_name`:** Optional, in `post_eval` and `post_trajectory`. The part of your agent
  that ran, for example `security-review`. The dashboards show the rating as a skill rating.
- **`request_id`:** `post_eval` returns the request ID of the rating. Give the request ID to
  `post_trajectory`, so core pairs the conversation with the rating.
- **Your own buttons:** If your agent asks with its own buttons or form, do not call
  `parse_eval_values`. Call `post_eval` with the value of each button.
- **Labels:** core labels each rating and each conversation with the label groups in
  `core/config.yaml`. The label groups that RateXp ships describe coding work. For your own
  agent, the admin of your core can define other label groups. See
  [Labels](../README.md#feature-labels).

For the exact requests of each call, see the
[SDK contract](../core/sdk/base/sdk_contract.md).

## Quick start: bundle the SDK with your agent

<!-- shared ../README.md sdk-quick-start -->
See [Agent developers](../README.md#or-agent-developers-bundle-the-ratexp-sdk-with-the-agent)
in the README.
<!-- /shared -->

### Or download one file

To use no package, download the SDK file from the core that gets the ratings. core writes its
own address into the file, so the file sends the ratings to that core:

<!-- tabs -->
**Python:**

```bash
curl -fsSL https://ratexp-core.westeurope.cloudapp.azure.com/get-python-sdk -o ratexp.py
```

**TypeScript:**

```bash
curl -fsSL https://ratexp-core.westeurope.cloudapp.azure.com/get-typescript-sdk -o ratexp.ts
```

- **Your own core:** If you run your own core, replace
  `https://ratexp-core.westeurope.cloudapp.azure.com` in the command with the address of your core.
- **Import the file in your code:** Put the file next to the code of your agent. In Python,
  keep `from ratexp import RateXp`. In TypeScript, import `RateXp` from the path of the file
  (for example `./ratexp`) in place of `@ratexp/ratexp`.

## The reply: any of the evals, in the person's own words

This section shows how to post the evals, and which eval values core finds in each reply.

Your agent posts the evals. `get_evals` gives the text and the two labels of each eval. For
example, your agent posts these evals:

```text
Overall, are you satisfied and did it meet your expectations? True / False
Did the agent actually solve what I wanted? True / False
```

The person answers in their own words, in any language. `parse_eval_values` asks the AI model
of core to read the reply:

| Reply of the person | Eval values |
|---|---|
| `satisfied yes, great review` | Satisfied: True |
| `satisfied yes, solved no, it missed the null check` | Satisfied: True, solved: False |
| `ja, alles gelöst` | Solved: True |
| `what about the tests?` | None |

Use the eval values this way:

- **Nothing stored:** `parse_eval_values` only reads the reply. To store a rating, call
  `post_eval` for each eval value.
- **Comment:** Give the whole reply as the `comment` of each rating. The dashboards show the
  comment with the rating.
- **Consent:** Your agent asks the person for consent to store the conversation, for example
  with a checkbox. Call `post_trajectory` only with the consent of the person. Without
  consent, the messages never leave your agent.
- **Cost:** Each `parse_eval_values` costs one call to the AI model.

The admin of core can change the prompt of the AI model. See `sdk` in
[Config](../core/README.md#config-every-key-in-configyaml).

## The messages: the shapes core reads

This section shows what to give as `messages` to `post_trajectory`.

Give the message list that your agent already sends to its model. core reads two shapes:

- **OpenAI Chat Completions:** Azure OpenAI and most OpenAI-compatible APIs use this shape.
  LangChain converts its messages to this shape with `convert_to_openai_messages`.
- **Anthropic Messages:** The Claude Agent SDK and the Anthropic client libraries use this
  shape.

core keeps the text, the tool calls, the tool results and the thinking of each message. core
keeps no images.

## Errors: what the SDK raises

When core does not take a request, the SDK raises a `RateXpError`. In TypeScript, the promise
rejects with a `RateXpError`. `status` holds the HTTP status of core:

| Status | Cause |
|---|---|
| `0` | core did not answer: no connection, or no answer in time (30 seconds by default). |
| `422` | An unknown eval name, or a message list in a shape that core does not read. |
| `502` | The AI model could not read the reply. Ask the person again. |
| `503` | core cannot read replies (`sdk.enabled` is false, or the AI model is not set up), or no destination accepted the rating. |
