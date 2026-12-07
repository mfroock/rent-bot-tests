"""Turn a business description into a validated state machine scheme using the assistant,
and change an existing scheme with a plain-language instruction."""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Protocol

from .schema import SCHEMA_VERSION, validate


class Completer(Protocol):
    def complete(self, messages: list[dict]) -> str: ...


class GenerationError(Exception):
    def __init__(self, message: str, errors: list[str], last_answer: str):
        super().__init__(message)
        self.errors = errors
        self.last_answer = last_answer


@dataclass
class GenerationResult:
    scheme: dict
    warnings: list[str]
    attempts: int


FORMAT_RULES = f"""You design business processes as finite state machines.
You answer with ONE JSON object that follows this format exactly:

{{
  "schema_version": "{SCHEMA_VERSION}",
  "name": "short process name",
  "description": "one or two sentences",
  "initial_state": "state_id",
  "states": [
    {{"id": "state_id", "name": "Readable name", "description": "what the business is waiting for here", "terminal": false, "on_enter": ["action_id"]}}
  ],
  "events": [
    {{"id": "event_id", "name": "Readable name", "description": "what happens", "source": "customer", "match": ["phrase the customer writes", "another phrase"]}}
  ],
  "transitions": [
    {{"id": "transition_id", "from": "state_id", "event": "event_id", "to": "state_id", "guard": "guard_id", "actions": ["action_id"], "say": "exact text the bot sends to the customer", "set_facts": {{"guard_id": true}}}}
  ],
  "timers": [
    {{"id": "timer_id", "in_state": "state_id", "after_seconds": 600, "event": "event_id"}}
  ],
  "actions": [
    {{"id": "action_id", "description": "what the business application must do"}}
  ],
  "guards": [
    {{"id": "guard_id", "description": "a yes/no condition the business application can check"}}
  ]
}}

Rules:
1. Reply with the JSON object only. No markdown, no comments, no text before or after it.
2. All ids are lowercase English snake_case, start with a letter, and are unique within their list.
3. "name" and "description" fields use the same language as the user's text.
4. A state is a situation where the business waits for something. An event is something that happens. Event "source" is one of: customer, staff, system, timer.
5. Every non-terminal state has at least one outgoing transition. Terminal states ("terminal": true) have none. Include at least one terminal state.
6. Every state must be reachable from "initial_state".
7. If several transitions leave the same state on the same event, every one of them must have a "guard". Otherwise use exactly one transition.
8. Use "timers" for deadlines and timeouts. The timer's event must have a transition from the timer's state. A terminal state has no timers.
9. "guard", "actions" and "on_enter" are optional. Every id used there must be defined in "guards" or "actions". "timers", "actions" and "guards" may be empty lists.
10. Include realistic failure paths: cancellation, no answer, payment failure, timeout, whatever fits this business. Keep the machine compact, usually 5 to 15 states.
11. Optional fields for the chat bot. "match" (customer events only): short phrases the customer may write, in the customer's language; "[photo]" means a photo is attached, "[any]" means any message. "say": the exact message the bot sends when the transition happens. A state may also have "say": the message sent when the bot enters it. "auto": true on a transition means the bot takes that step by itself, without waiting for anyone. "set_facts": guard values that become true or false when the transition happens; "initial_facts" (top level, same shape) gives the values at the start. Leave these fields out when you are not sure."""

SYSTEM_PROMPT = FORMAT_RULES

MODIFY_RULES = """

You are editing an EXISTING scheme. Apply the user's instruction and return the COMPLETE updated scheme, not a patch.
Keep every existing id, name and description exactly as they are unless the instruction requires changing them.
Do not remove states, events, transitions, actions or guards the instruction does not mention.
Do not add a "layout" field."""


def strip_think(text: str) -> str:
    """Drop Qwen's thinking: everything up to the last </think> (the opening tag may sit in the chat template),
    and a <think> block cut off by a timeout."""
    text = re.split(r"</think>", text or "", flags=re.IGNORECASE)[-1]
    return re.sub(r"<think>.*", "", text, flags=re.DOTALL | re.IGNORECASE).strip()


def extract_json(text: str) -> object:
    """Pull the JSON object out of a model answer (handles <think> blocks and markdown fences)."""
    text = strip_think(text)
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in the answer")
    return json.loads(text[start:end + 1])


def _converse(messages: list[dict], client: Completer, max_repairs: int) -> GenerationResult:
    """Ask, validate, and send errors back to the assistant until the scheme is valid or attempts run out."""
    errors: list[str] = []
    answer = ""
    for attempt in range(1, max_repairs + 2):
        answer = client.complete(messages)
        try:
            scheme = extract_json(answer)
        except (ValueError, json.JSONDecodeError) as exc:
            errors = [f"your answer was not valid JSON: {exc}"]
        else:
            if isinstance(scheme, dict):
                scheme.setdefault("schema_version", SCHEMA_VERSION)
            result = validate(scheme)
            if result.ok:
                return GenerationResult(scheme, result.warnings, attempt)
            errors = result.errors
        messages.append({"role": "assistant", "content": answer})
        messages.append({"role": "user", "content":
                         "The JSON is invalid:\n- " + "\n- ".join(errors) +
                         "\nReturn the corrected, complete JSON object only."})
    raise GenerationError(
        f"the assistant did not produce a valid scheme after {max_repairs + 1} attempts", errors, answer)


def generate(description: str, client: Completer, *, max_repairs: int = 3) -> GenerationResult:
    """Business description in, validated scheme out."""
    if not description or not description.strip():
        raise ValueError("business description must not be empty")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Business description:\n" + description.strip()},
    ]
    return _converse(messages, client, max_repairs)


def modify(scheme: dict, instruction: str, client: Completer, *, max_repairs: int = 3) -> GenerationResult:
    """Apply a plain-language instruction to an existing scheme. Editor layout positions are kept for surviving states."""
    if not instruction or not instruction.strip():
        raise ValueError("instruction must not be empty")
    if not isinstance(scheme, dict):
        raise ValueError("scheme must be an object")
    current = copy.deepcopy(scheme)
    layout = current.pop("layout", None)

    user = "Current scheme:\n" + json.dumps(current, ensure_ascii=False, indent=2)
    known = validate(current)
    if not known.ok:
        user += "\n\nThe current scheme has these problems; fix them as well:\n- " + "\n- ".join(known.errors)
    user += "\n\nInstruction:\n" + instruction.strip()

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT + MODIFY_RULES},
        {"role": "user", "content": user},
    ]
    result = _converse(messages, client, max_repairs)

    if isinstance(layout, dict):
        state_ids = {s["id"] for s in result.scheme["states"]}
        kept = {sid: pos for sid, pos in layout.items() if sid in state_ids}
        if kept:
            result.scheme["layout"] = kept
    return result
