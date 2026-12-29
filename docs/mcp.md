# MCP: rate in any AI app

- [How the MCP works](#how-the-mcp-works-the-ai-of-the-app-asks)
- [Quick start](#quick-start-connect-the-mcp)
- [Tools and prompt](#tools-and-prompt-what-the-ai-of-the-app-gets)
- [The ratings](#the-ratings-what-core-stores)
- [The conversation](#the-conversation-stored-after-a-yes)

## How the MCP works: the AI of the app asks

The RateXp MCP is for AI apps without the RateXp plugin, for example claude.ai, ChatGPT or
VS Code. The AI of the app posts the evals to the person, reads the reply of the person, and
stores the value of each eval that the reply answers. After a yes of the person, the AI also
stores the conversation.

The chart shows each step and its call to core:

```mermaid
sequenceDiagram
    participant P as Person
    participant A as AI of the app
    participant C as RateXp core
    P->>A: Rate command, or a task ends
    A->>C: get_evals
    C-->>A: The evals: the text and the two labels of each eval
    A->>P: Post the evals
    opt A skill ran in the session
        A->>P: Also ask: rate the last skill run, the whole session, or both?
    end
    A->>P: Also ask: store this conversation?
    P->>A: Reply in own words
    A->>C: post_eval, one time for each answered eval
    C-->>A: stored, with the request_id of the rating
    opt The person says yes to store the conversation
        A->>C: post_trajectory, with the request_ids of the reply
        C->>C: Mask the personal data, add the labels
    end
```

- **Post only:** The MCP stores eval values and conversations. Nobody can read the stored
  ratings or conversations through the MCP.
- **Plugin or MCP:** In Claude Code and the Cursor CLI, install the RateXp plugin or connect
  the RateXp MCP, not both. <strong style="color: #e23a2e">RateXp does not support the Cursor
  CLI anymore: Cursor changed its CLI to Grok Build. Support for Grok Build comes
  later.</strong>

## Quick start: connect the MCP

<!-- shared ../README.md mcp-quick-start -->
See [Anyone](../README.md#or-anyone-connects-the-ratexp-mcp-to-their-ai-app) in the README.
<!-- /shared -->

- **Your own core:** If you run your own core, replace
  `https://ratexp-core.westeurope.cloudapp.azure.com` with the address of your core.

## Tools and prompt: what the AI of the app gets

| Name | Kind | What the name does |
|---|---|---|
| `get_evals` | Tool | Gives the evals, the default eval first: the text of each eval, its good label and its bad label, and what each label means. With `end_of_task` true, core gives the evals after about one in five finished tasks (`default_survey_every`), and no evals the other times. With the evals, core gives `trajectory_consent`: the line that asks the person to store the conversation. |
| `post_eval` | Tool | Stores the value that the person gave one eval: `true` for the good label, `false` for the bad label, and the whole reply of the person as the comment. With `skill_name`, the rating is for the run of that skill. With `model`, the rating has the name of the AI model. Gives the `request_id` of the rating. |
| `post_trajectory` | Tool | Stores the conversation with the ratings of one reply, by their `request_id`s. Without `messages`, gives a command that uploads the session file. With `messages`, stores the conversation that the AI wrote out. See [The conversation](#the-conversation-stored-after-a-yes). |
| `rate` | Prompt | Asks the AI to post the evals, and to store the value of each eval that the reply answers. In Claude Code, type `/mcp__ratexp__rate`. The words are `mcp.rate_prompt` in `core/config.yaml`. |

- **Instructions:** core also tells the AI of the app when to offer the evals, what to rate
  after a skill ran, and to store only the values that the person gave. The words are
  `mcp.instructions` in
  `core/config.yaml`. See [core](../core/README.md#config-every-key-in-configyaml).
- **The AI reads the reply:** The AI of the app sets `true` or `false` from the words of the
  person. By the rules in `mcp.instructions`, an unclear answer ("kind of") stores nothing.
  The whole reply goes along as the comment of each eval, so the dashboards show what the
  person wrote.

## The ratings: what core stores

- **Agent:** `mcp:<app>`: the name that the AI app sends, in lower case with dashes, for
  example `mcp:claude-code` or `mcp:visual-studio-code`. Thus, the dashboards show each app
  apart from the plugin.
- **Model:** The AI names the model that it runs on: the exact model ID when its
  instructions give one, else the name that it knows, also without a version. core adds the name to the
  agent as the second word: `mcp:chatgpt gpt-6.3`. The AI app sends only its own name, so only the AI
  knows the model, and the AI can name it wrong. When the AI does not know the model, the
  dashboards show no model. A Claude Code session file has the model of each answer, and the
  dashboards show that model.
- **Skill or session:** After a skill ran, the AI of the app asks the person what to rate: the
  last run of the skill, the whole session, or both. A skill rating has the name of the skill.
  The dashboards show the rating as a skill rating.
- **Skill name:** core stores the name of a skill only with letters, digits and `_ : . -`, at
  most 128 characters, as the plugin does. core refuses `ratexp` and `ratexp:<name>`.
- **Session:** An app that keeps an MCP session gives the same session ID to each rating of
  the session. For an app without an MCP session, core gives each rating its own session ID.
- **Labels:** core labels each rating from its comment, as core labels every rating.
- **Rate limit:** core counts the requests of each MCP session apart. An app without an MCP
  session counts with the other requests from its address.
- **Switch:** `mcp.enabled` in [`core/config.yaml`](../core/config.yaml) switches the MCP on
  or off. When `enabled` is false, core answers `404` at `/mcp`. See
  [core](../core/README.md#config-every-key-in-configyaml).

## The conversation: stored after a yes

`get_evals` gives the line "Store this conversation with your ratings? Personal data is masked
before it is stored." The AI of the app posts the line after the evals, with Yes and No. Only
after a clear yes, the AI calls `post_trajectory` with the `request_id` of each rating of the
reply. core stores the conversation one time for each rating, under the `request_id` of the
rating.

- **Skill run:** For a skill rating, core keeps only the last run of the skill, as the plugin
  does. The run ends at the next message of the person after the answer of the AI, unless the
  answer asks the person something. In a written copy, `skill_start` gives the message where
  the skill run starts.
- **Masking:** core masks the personal data before core stores the conversation. The line in
  `get_evals` says "Personal data is masked" only when `redaction.enabled` is on. See
  [Redaction](../README.md#feature-redaction).
- **Size:** A conversation larger than `max_transcript_bytes` becomes a stub, as for each
  conversation. core refuses a session file larger than `max_body_bytes`. See
  [core](../core/README.md#config-every-key-in-configyaml).
- **Switch:** When `mcp.trajectories` in [`core/config.yaml`](../core/config.yaml) is false,
  `get_evals` gives no line, and `post_trajectory` stores nothing.

The way of the conversation to core depends on the AI app:

<!-- tabs -->
**Claude Code, the Cursor CLI and Grok Build:**

- **Upload command:** `post_trajectory` without `messages` gives a shell command. The AI runs
  the command. The command finds the session file by `CLAUDE_CODE_SESSION_ID` or
  `CURSOR_CONVERSATION_ID`, and sends the session file to `/post-trajectory`. The session file
  does not go through the AI.
- **Grok Build:** Grok Build is the new name of Cursor. Its CLI and its desktop app write the
  Cursor session file under `~/.grok`, and the command looks there too. Grok Build can leave
  the file empty: then the command sends nothing, and the AI writes the conversation out.
- **Upload token:** The command holds a token for one upload, valid for 10 minutes.
- **What core keeps:** core keeps the conversation before the rating. core removes the calls
  of the RateXp tools and the earlier ratings of the session.
- **Upload fails:** If the command cannot run or fails, the AI writes the conversation out, as
  in the other AI apps.

**Other AI apps:**

- **Written copy:** The AI writes each message of the conversation into `messages`: the words
  of the person, the answers of the AI, and each tool call with a short result. The AI leaves
  out all of the rating: the request to rate, its question what to rate, the evals and the
  reply. The copy is the copy of the AI, not a record of the app.
- **Long conversation:** The AI needs more time for a long conversation.
