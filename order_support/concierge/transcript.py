# ABOUTME: Turns the concierge's conversation (OpenAI Agents SDK input items) into transcript entries, so
# a specialist's judge can read what the customer and the concierge said before the specialist was asked.

import json
from typing import Any

_RESULT_CHARS = 2000


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content if isinstance(part, dict))


def _arguments(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def concierge_transcript(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The concierge's conversation as transcript entries, in order.

    Each specialist's reply reaches the concierge as a call result, so it's labelled as the result
    of the concierge's call, never as a tool result of the specialist reading it: to that specialist
    it's another agent's message, not the store's records.
    """
    entries: list[dict[str, Any]] = []
    for item in items:
        kind = item.get("type")
        if kind == "function_call":
            entries.append(
                {
                    "concierge_call": item["name"],
                    "id": item["call_id"],
                    "input": _arguments(item["arguments"]),
                }
            )
        elif kind == "function_call_output":
            entries.append(
                {
                    "concierge_call_result_for": item["call_id"],
                    "text": str(item["output"])[:_RESULT_CHARS],
                }
            )
        elif item.get("role") == "user":
            entries.append({"from": "customer, to the concierge", "text": _text(item["content"])})
        elif item.get("role") == "assistant":
            entries.append({"from": "concierge", "text": _text(item["content"])})
    return entries
