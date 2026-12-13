# MCP: rate in any AI app

- [How the MCP works](#how-the-mcp-works-the-ai-of-the-app-asks)
- [Quick start](#quick-start-connect-the-mcp)
- [Tools and prompt](#tools-and-prompt-what-the-ai-of-the-app-gets)
- [The ratings](#the-ratings-what-core-stores)

## How the MCP works: the AI of the app asks

The RateXp MCP is for AI apps without the RateXp plugin, for example claude.ai, ChatGPT or
VS Code. The AI of the app posts the evals to the person, reads the reply of the person, and
stores the value of each eval that the reply answers.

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
    P->>A: Reply in own words
    A->>C: post_eval, one time for each answered eval
    C-->>A: stored
```

- **Post only:** The MCP stores eval values. Nobody can read the stored ratings through the
  MCP. The MCP sends no conversation.
- **Plugin or MCP:** In Claude Code and the Cursor CLI, install the RateXp plugin or connect
  the RateXp MCP, not both. Only the plugin also stores the conversation, with the consent of
  the person.

## Quick start: connect the MCP

<!-- shared ../README.md mcp-quick-start -->
See [Anyone](../README.md#or-anyone-connects-the-ratexp-mcp-to-their-ai-app) in the README.
<!-- /shared -->

- **Your own core:** If you run your own core, replace
  `https://ratexp-core.azurewebsites.net` with the address of your core.

## Tools and prompt: what the AI of the app gets

| Name | Kind | What the name does |
|---|---|---|
| `get_evals` | Tool | Gives the evals, the default eval first: the text of each eval, its good label and its bad label, and what each label means. With `end_of_task` true, core gives the evals after about one in five finished tasks (`default_survey_every`), and no evals the other times. |
| `post_eval` | Tool | Stores the value that the person gave one eval: `true` for the good label, `false` for the bad label, and the whole reply of the person as the comment. With `skill_name`, the rating is for the run of that skill. |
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
- **Skill or session:** After a skill ran, the AI of the app asks the person what to rate: the
  last run of the skill, the whole session, or both. A skill rating has the name of the skill.
  The dashboards show the rating as a skill rating, without the conversation of the skill run.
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
