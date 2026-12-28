"""Build the ATIF trajectory of one MCP rating (see api/serve_mcp.py): from the session file that
Claude Code or the Cursor CLI uploads, or from the messages that the AI of a chat app writes out.

The AI stores the conversation after the person rated it, so a session file also holds the
ratings: RateXp's tool calls, the evals that the AI posted and the replies. A rating covers the
conversation before it, without the earlier ratings. A skill rating covers only the newest run of the skill, which
ends as in the plugins (run_end in plugins/claude-code/ratexp-claude.sh): at the first message
of the person after the AI replied, unless the reply asked the person something.
"""

from __future__ import annotations

import json
import re

# A session file is the .jsonl that the plugins upload, so the line readers of
# build_trajectory.py apply here unchanged.
from api.build_trajectory import (
    _parse_line,
    _text_from_content,
    claude_jsonl_to_atif,
    cursor_jsonl_to_atif,
)
from modules.atif_conversion.convert_to_atif import convert_to_atif

# RateXp's tools as an app names them: mcp__ratexp__post_eval in Claude Code, the bare name
# in the input of Cursor's CallDynamicTool.
_RATEXP_TOOL = re.compile(r"(?:^|[_.:])(get_evals|post_eval|post_trajectory)$")
# The tools that ask the person something: the answer is still part of the skill run.
_ASKING_TOOLS = frozenset({"AskUserQuestion", "AskQuestion"})
# A question mark that ends a sentence, as the plugins' run_end finds one.
_QUESTION = re.compile(r"\?(\s|$)")


def atif_of_session_file(
    raw: str, *, skill_name: str | None, session_id: str | None, agent: str
) -> dict:
    """The ATIF trajectory of what a rating covers in a Claude Code or Cursor session file.
    Raises ValueError when the file holds no rating, nothing before it, or no run of the
    skill."""
    entries = [entry for entry in map(_parse_line, raw.splitlines()) if entry is not None]
    rounds = _rating_rounds(entries)
    rating_being_stored = _rating_not_written_yet(entries, after=rounds[-1][1] if rounds else 0)
    if rating_being_stored:
        rounds.append(rating_being_stored)
    if not rounds:
        raise ValueError("the session file holds no rating of RateXp")
    # Everything before the newest rating, without the earlier ratings.
    covered = _without_ratexp(
        [
            entry
            for i, entry in enumerate(entries[: rounds[-1][0]])
            if not any(start <= i < end for start, end in rounds)
        ]
    )
    if skill_name:
        start = _skill_run_start(covered, skill_name)
        covered = covered[start : _run_end([_turn(entry) for entry in covered], start)]
    # Claude Code writes the kind of each line beside it; Cursor writes only the role.
    is_claude_code = any(entry.get("type") in ("user", "assistant") for entry in entries)
    to_atif = claude_jsonl_to_atif if is_claude_code else cursor_jsonl_to_atif
    jsonl = "\n".join(json.dumps(entry) for entry in covered)
    atif = to_atif(jsonl, session_id=session_id, agent=agent)
    if not atif["steps"]:
        raise ValueError("the session file holds no conversation before the rating")
    return atif


def atif_of_written_messages(
    messages: list[dict], *, skill_start: int | None, session_id: str | None, agent: str
) -> dict:
    """The ATIF trajectory of the messages that the AI wrote out: each with its role, its
    content and, for a tool call, tool_name and tool_input. With skill_start, the number of the
    message where a skill run starts, counted from 1, only that run. Raises ValueError for a
    skill_start outside the messages."""
    if skill_start is not None:
        if not 1 <= skill_start <= len(messages):
            raise ValueError(f"skill_start must be a message number from 1 to {len(messages)}")
        turns = [(m["role"], _asks(m["content"], [m.get("tool_name")])) for m in messages]
        messages = messages[skill_start - 1 : _run_end(turns, skill_start - 1)]
    # The OpenAI shape that convert_to_atif reads: a tool call rides on its assistant message.
    openai_messages = []
    for n, message in enumerate(messages, 1):
        openai_message = {"role": message["role"], "content": message["content"]}
        if message["role"] == "assistant" and message.get("tool_name"):
            call = {"name": message["tool_name"], "arguments": message.get("tool_input", "")}
            openai_message["tool_calls"] = [
                {"id": f"call_{n}", "type": "function", "function": call}
            ]
        openai_messages.append(openai_message)
    return convert_to_atif(openai_messages, session_id=session_id, agent=agent)


def _run_end(turns: list[tuple[str, bool]], start: int) -> int:
    """Where the run that starts at `start` ends, from the role of each turn ("user" only for
    the person speaking) and whether the turn asks the person something."""
    replied = asked = False
    for i in range(start, len(turns)):
        role, asks = turns[i]
        if role == "user":
            if replied and not asked:
                return i
            asked = False
        elif role == "assistant":
            replied, asked = True, asks
    return len(turns)


def _rating_rounds(entries: list[dict]) -> list[tuple[int, int]]:
    """Where each rating starts and ends, oldest first. A rating is the person's reply and the
    post_eval calls for it. It starts earlier at the evals that RateXp posted, when only talk
    lies between them and the reply, and at the person's request to rate just before them. It
    ends where the person speaks again."""
    last_post_of_reply: dict[int, int] = {}
    for i, entry in enumerate(entries):
        if "post_eval" in _ratexp_tools(entry):
            reply = next((j for j in range(i, -1, -1) if _is_person(entries[j])), i)
            last_post_of_reply[reply] = i
    rounds = []
    for reply, last_post in last_post_of_reply.items():
        end = next(
            (j for j in range(last_post + 1, len(entries)) if _is_person(entries[j])), len(entries)
        )
        rounds.append((_rating_start(entries, reply), end))
    return rounds


def _rating_not_written_yet(entries: list[dict], after: int) -> tuple[int, int] | None:
    """The rating that the upload command stores, when the file holds the evals but not yet
    the post_eval calls: Grok Build writes a turn, the person's message too, only after the
    turn ends, and the command runs in the turn that calls post_eval. So the file stops at
    the evals or at the reply to them. None when no evals of RateXp end the file after
    `after`, the end of the newest rating that the file holds."""
    start = _rating_start(entries, len(entries))
    return (start, len(entries)) if after <= start < len(entries) else None


def _rating_start(entries: list[dict], reply: int) -> int:
    call = None
    for i in range(reply - 1, -1, -1):
        if "get_evals" in _ratexp_tools(entries[i]):
            if not _get_evals_said_ask_false(entries, entries[i]):
                call = i
            break
        if any(not _is_ratexp_call(block) for block in _tool_uses(entries[i])):
            break  # work happened after the evals: the reply rates without them
    if call is None:
        return reply
    # Cursor writes the AI's words and the call in one line. At the end of a task the words
    # are the AI's last words and stay; after the person asked to rate, they lead to the evals.
    keeps_words = bool(_text_from_content(_content(entries[call]))) and _offered_after_a_task(
        entries[call]
    )
    start = call + 1 if keeps_words else call
    for i in range(start - 1, -1, -1):
        if _is_person(entries[i]):
            return i  # the AI did nothing but fetch the evals: the person asked to rate
        content = _content(entries[i])
        if _role(entries[i]) == "assistant" and (
            _text_from_content(content)
            or any(not _is_ratexp_call(block) for block in _tool_uses(entries[i]))
        ):
            break  # the AI finished a task and offered the evals on its own
    return start


def _offered_after_a_task(call: dict) -> bool:
    """Whether the get_evals call of a line came at the end of a task (end_of_task true), not
    after the person asked to rate. Cursor logs the arguments of a call in input.arguments; a
    call logged without its arguments counts as at the end of a task, so the AI's words stay."""
    for block in _tool_uses(call):
        match = _RATEXP_TOOL.search(_tool_name(block))
        if not match or match.group(1) != "get_evals" or block.get("name") == "GetDynamicTools":
            continue  # another call, or Cursor's GetDynamicTools that only loads the tool
        inputs = block.get("input") if isinstance(block.get("input"), dict) else {}
        arguments = inputs.get("arguments") if block.get("name") == "CallDynamicTool" else inputs
        return not isinstance(arguments, dict) or arguments.get("end_of_task") is True
    return True


def _without_ratexp(entries: list[dict]) -> list[dict]:
    """The entries without RateXp's tool calls and their results."""
    ratexp_ids = {
        block.get("id")
        for entry in entries
        for block in _tool_uses(entry)
        if _is_ratexp_call(block)
    }

    def is_ratexp(block) -> bool:
        return isinstance(block, dict) and (
            (block.get("type") == "tool_use" and _is_ratexp_call(block))
            or (block.get("type") == "tool_result" and block.get("tool_use_id") in ratexp_ids)
        )

    kept: list[dict] = []
    for entry in entries:
        content = _content(entry)
        if isinstance(content, list) and any(map(is_ratexp, content)):
            blocks = [block for block in content if not is_ratexp(block)]
            if not blocks:
                continue
            entry = _with_content(entry, blocks)
        kept.append(entry)
    return kept


def _skill_run_start(entries: list[dict], skill_name: str) -> int:
    """The entry that starts the newest run of the skill: Claude Code's Skill call or
    /<skill> command, or the line that names the skill's SKILL.md, as Cursor writes."""
    command = f"<command-name>/{skill_name}</command-name>"
    skill_file = f"/skills/{skill_name}/SKILL.md"
    for i in range(len(entries) - 1, -1, -1):
        entry = entries[i]
        if any(
            block.get("name") == "Skill" and (block.get("input") or {}).get("skill") == skill_name
            for block in _tool_uses(entry)
        ):
            return i
        text = json.dumps(_content(entry))
        if (_is_person(entry) and command in text) or skill_file in text:
            return i
    raise ValueError(f"the session file holds no run of the skill {skill_name!r}")


def _content(entry: dict):
    """The content of a line: on the line itself, or one level down in its message (Claude
    Code, and one of the two shapes Cursor writes)."""
    if "content" in entry:
        return entry["content"]
    message = entry.get("message")
    return message.get("content") if isinstance(message, dict) else None


def _with_content(entry: dict, content: list) -> dict:
    if "content" in entry:
        return {**entry, "content": content}
    return {**entry, "message": {**entry["message"], "content": content}}


def _role(entry: dict) -> str | None:
    if entry.get("type", "user") not in ("user", "assistant"):
        return None  # Claude Code's own records, such as api-request-blob with a user message
    message = entry.get("message")
    return entry.get("role") or (message.get("role") if isinstance(message, dict) else None)


def _is_person(entry: dict) -> bool:
    """The person speaking: a user line that carries no tool result and no text of the app's
    own (Claude Code's isMeta, such as a skill's instructions)."""
    content = _content(entry)
    return (
        _role(entry) == "user"
        and not entry.get("isMeta")
        and not (
            isinstance(content, list)
            and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
        )
    )


def _turn(entry: dict) -> tuple[str, bool]:
    """The role of a line for _run_end, and whether it asks the person something."""
    if _is_person(entry):
        return "user", False
    if _role(entry) != "assistant":
        return "", False
    names = [_tool_name(block) for block in _tool_uses(entry)]
    return "assistant", _asks(_text_from_content(_content(entry)), names)


def _asks(text: str, tool_names: list[str | None]) -> bool:
    return bool(_QUESTION.search(text or "")) or any(name in _ASKING_TOOLS for name in tool_names)


def _tool_uses(entry: dict) -> list[dict]:
    content = _content(entry)
    if _role(entry) != "assistant" or not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]


def _tool_name(block: dict) -> str:
    """The name of a tool call; for Cursor's CallDynamicTool, the name of the tool it calls."""
    arguments = block.get("input")
    inner = arguments.get("toolName") if isinstance(arguments, dict) else None
    return str(inner or block.get("name") or "")


def _is_ratexp_call(block: dict) -> bool:
    """A call of one of RateXp's tools, or Claude Code's ToolSearch that loads them."""
    if _RATEXP_TOOL.search(_tool_name(block)):
        return True
    query = (block.get("input") or {}).get("query") if block.get("name") == "ToolSearch" else None
    return isinstance(query, str) and bool(re.search(r"get_evals|post_eval|post_trajectory", query))


def _ratexp_tools(entry: dict) -> set[str]:
    """The tools of RateXp that a line calls. Cursor's GetDynamicTools only loads a tool, as
    Claude Code's ToolSearch does: Cursor can load post_eval before it posts the evals."""
    return {
        match.group(1)
        for block in _tool_uses(entry)
        if block.get("name") != "GetDynamicTools"
        and (match := _RATEXP_TOOL.search(_tool_name(block)))
    }


def _get_evals_said_ask_false(entries: list[dict], call: dict) -> bool:
    """Whether get_evals answered this call with ask false. Cursor logs no tool results."""
    ids = {block.get("id") for block in _tool_uses(call)}
    for entry in entries:
        content = _content(entry)
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("tool_use_id") in ids:
                result = _text_from_content(block.get("content"))
                return bool(re.search(r'"ask"\s*:\s*false', result))
    return False
