"""Context inspection -- what is actually being sent to the model.

Backs the web UI's "context" button. Answers three questions:

1. How big is the context right now (tokens)?
2. What exactly does the system prompt say?
3. What are the most recent messages?

**Why estimation and not the provider's count**: the real ``input_tokens``
only comes back after a request has been made, and a "show me the context"
button must work before the next message is sent. So tokens are estimated
locally with tiktoken.

**Why the estimates are labelled approximate**: the encoding used here
(``cl100k_base``) is OpenAI's, not the model's actual tokenizer. For English
prose it lands within a few percent; for CJK it overestimates because those
tokenizers split multi-byte characters more aggressively. The UI shows ``~``
and the counts are only meant for "am I near the limit?" decisions.

**Why text dumps are debug-only**: the system prompt alone is several KB.
Shipping it on every click would dwarf the numbers the user actually wants.
"""

from __future__ import annotations

from typing import Any

from .models import ContextOut

#: How many recent messages to include in a debug dump.
DEFAULT_DEBUG_MESSAGES = 8

#: Encoding used for estimation. See module docs for why it is approximate.
_ENCODING_NAME = "cl100k_base"

_encoder: Any = None


def _get_encoder():
    """Lazily build the tokenizer.

    Returns ``None`` when tiktoken is unavailable -- the caller then falls
    back to a character-based estimate instead of failing.
    """
    global _encoder
    if _encoder is None:
        try:
            import tiktoken

            _encoder = tiktoken.get_encoding(_ENCODING_NAME)
        except Exception:  # noqa: BLE001 - optional dependency
            _encoder = False
    return _encoder or None


def count_tokens(text: str) -> int:
    """Estimate tokens for a piece of text.

    Falls back to ``len(text) / 4`` (the usual rough ratio for English) when
    tiktoken is missing. Never negative, never raises.
    """
    if not text:
        return 0
    enc = _get_encoder()
    if enc is None:
        return max(1, len(text) // 4)
    try:
        return len(enc.encode(text))
    except Exception:  # noqa: BLE001 - never break the endpoint
        return max(1, len(text) // 4)


def _tool_schema_text(tools: list) -> str:
    """Flatten tool schemas into text so they can be counted.

    Only ``name`` / ``description`` / ``args`` matter for size; serializing
    the whole ``StructuredTool`` would pull in objects that do not affect
    token count.
    """
    import json

    parts: list[str] = []
    for t in tools:
        name = getattr(t, "name", "") or ""
        desc = getattr(t, "description", "") or ""
        args = getattr(t, "args", {}) or {}
        try:
            args_text = json.dumps(args, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            args_text = str(args)
        parts.append(f"{name}\n{desc}\n{args_text}")
    return "\n".join(parts)


def _message_text(msg: Any) -> str:
    """Extract the text of a LangChain message for counting."""
    content = getattr(msg, "content", "")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        # Multimodal / structured content: keep only text parts
        chunks = []
        for part in content:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict) and part.get("type") == "text":
                chunks.append(str(part.get("text", "")))
        text = "\n".join(chunks)
    else:
        text = str(content or "")

    # Tool calls are serialized into the request too, so they cost tokens
    calls = getattr(msg, "tool_calls", None) or []
    if calls:
        try:
            import json

            text += "\n" + json.dumps(calls, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text += "\n" + str(calls)
    return text


def _message_to_dict(msg: Any, index: int) -> dict[str, Any]:
    """Convert one LangChain message into a compact dict for display."""
    kind = type(msg).__name__
    role = {
        "HumanMessage": "user",
        "AIMessage": "assistant",
        "SystemMessage": "system",
        "ToolMessage": "tool",
    }.get(kind, kind.lower())

    text = _message_text(msg)
    out: dict[str, Any] = {
        "index": index,
        "role": role,
        "chars": len(text),
        "tokens": count_tokens(text),
        # Truncate for transport; the full text is rarely needed in a debug view
        "content": text if len(text) <= 4000 else text[:4000] + "\n...[truncated]",
    }
    # Mode reminders are appended as user messages, so they show up as
    # role=user. Flag them: otherwise a debug view looks like the user typed
    # the same instruction twice.
    if text.lstrip().startswith("<system-reminder>"):
        out["system_reminder"] = True
        out["role"] = "reminder"

    name = getattr(msg, "name", None)
    if name:
        out["name"] = name
    tool_call_id = getattr(msg, "tool_call_id", None)
    if tool_call_id:
        out["tool_call_id"] = tool_call_id
    return out


async def build_context(
    thread_id: str,
    mode: str,
    model_name: str,
    agent: Any,
    raw_messages: list,
    debug: bool = False,
    debug_messages: int = DEFAULT_DEBUG_MESSAGES,
) -> ContextOut:
    """Assemble a context snapshot.

    Args:
        thread_id: Session id.
        mode: Agent mode used to build the prompt.
        model_name: Model name (reported, never embedded in the prompt).
        agent: A ``BaseAgent`` instance -- supplies the prompt and API tools.
        raw_messages: LangChain messages from the checkpointer.
        debug: When true, include the system prompt text and recent messages.
        debug_messages: How many trailing messages to include when debugging.

    Returns:
        A fully populated :class:`ContextOut`.
    """
    prompt = agent.build_prompt()
    tools = list(getattr(agent, "api_tools", ()) or ())

    system_text = prompt.text
    tools_text = _tool_schema_text(tools)

    message_texts = [_message_text(m) for m in raw_messages]

    system_tokens = count_tokens(system_text)
    tools_tokens = count_tokens(tools_text)
    messages_tokens = sum(count_tokens(t) for t in message_texts)

    out = ContextOut(
        thread_id=thread_id,
        mode=mode,
        model=model_name,
        system_tokens=system_tokens,
        tools_tokens=tools_tokens,
        messages_tokens=messages_tokens,
        total_tokens=system_tokens + tools_tokens + messages_tokens,
        system_chars=len(system_text),
        message_count=len(raw_messages),
    )

    if debug:
        out.system_prompt = system_text
        out.system_sections = {
            name: len(text) for name, text in prompt.sections.items()
        }
        out.tools = [getattr(t, "name", "") for t in tools]

        # Most recent N, kept in chronological order
        tail = raw_messages[-debug_messages:] if debug_messages > 0 else []
        start = max(0, len(raw_messages) - len(tail))
        out.messages = [
            _message_to_dict(m, start + i) for i, m in enumerate(tail)
        ]

    return out


__all__ = [
    "DEFAULT_DEBUG_MESSAGES",
    "build_context",
    "count_tokens",
]
