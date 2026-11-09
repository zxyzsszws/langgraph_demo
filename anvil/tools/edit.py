"""edit tool -- modify files by exact text replacement.

Follows pi coding agent's edit semantics:

    pi-coding-agent/dist/core/tools/edit.js
    pi-coding-agent/dist/core/tools/edit-diff.js

Core rules:

1. **Exact text replacement**, not a whole-file rewrite -- saves tokens
   and makes accidental deletions unlikely.
2. **One call may carry multiple edits[]**, each an independent
   replacement.
3. **Every oldText matches the ORIGINAL file** (not incrementally), and
   the regions must not overlap.
4. **oldText must be unique** -- multiple occurrences is an error that
   asks the model for more context.
5. **Fuzzy match as a fallback** -- if exact matching fails, normalize
   (strip trailing whitespace / smart quotes / dashes / special spaces)
   and try once more, to absorb small model mistakes.
6. **Preserves BOM and the original line ending** (CRLF / LF).
7. **Serializes writes per file** so concurrent edits cannot clobber.
8. Returns a **line-numbered diff** for humans, not just a bare ack.
"""

from __future__ import annotations

import difflib
from typing import Any

from langchain_core.tools import tool

from ._common import (
    detect_line_ending,
    lock_for,
    normalize_for_fuzzy_match,
    normalize_to_lf,
    read_text,
    resolve_path,
    restore_line_endings,
    split_bom,
    split_lines_with_endings,
    write_text,
)


# --------------------------------------------------------------------------
# Argument normalization (mirrors pi's prepareEditArguments)
# --------------------------------------------------------------------------
def _is_single_edit(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("oldText", value.get("old_text")), str)
        and isinstance(value.get("newText", value.get("new_text")), str)
    )


def normalize_edits(edits: Any) -> list[dict[str, str]]:
    """Normalize the many shapes of ``edits`` into
    ``[{"old_text":..., "new_text":...}]``.

    Some models pass ``edits`` as a JSON string, or as a single edit
    object instead of an array. Accept all of them here so the call does
    not fail at schema validation.
    """
    if isinstance(edits, str):
        import json

        try:
            parsed = json.loads(edits)
        except json.JSONDecodeError:
            raise ValueError("edits must be a JSON array.") from None
        edits = parsed

    if _is_single_edit(edits):
        edits = [edits]
    elif isinstance(edits, dict):
        edits = [edits]

    if not isinstance(edits, list):
        raise ValueError("edits must be an array.")

    out: list[dict[str, str]] = []
    for i, e in enumerate(edits):
        if not isinstance(e, dict):
            raise ValueError(f"edits[{i}] must be an object with oldText / newText.")
        old = e.get("oldText", e.get("old_text"))
        new = e.get("newText", e.get("new_text"))
        if not isinstance(old, str) or not isinstance(new, str):
            raise ValueError(
                f"edits[{i}] is missing oldText or newText "
                f"(both must be strings)."
            )
        out.append({"old_text": old, "new_text": new})
    return out


# --------------------------------------------------------------------------
# Matching and applying
# --------------------------------------------------------------------------
def _fuzzy_find(content: str, old_text: str) -> dict[str, Any]:
    """Try an exact match first, then a fuzzy one."""
    idx = content.find(old_text)
    if idx != -1:
        return {
            "found": True,
            "index": idx,
            "length": len(old_text),
            "fuzzy": False,
            "content": content,
        }

    fuzzy_content = normalize_for_fuzzy_match(content)
    fuzzy_old = normalize_for_fuzzy_match(old_text)
    idx = fuzzy_content.find(fuzzy_old)
    if idx == -1:
        return {"found": False, "index": -1, "length": 0, "fuzzy": False, "content": content}
    return {
        "found": True,
        "index": idx,
        "length": len(fuzzy_old),
        "fuzzy": True,
        "content": fuzzy_content,
    }


def _count_occurrences(content: str, old_text: str) -> int:
    fuzzy_content = normalize_for_fuzzy_match(content)
    fuzzy_old = normalize_for_fuzzy_match(old_text)
    return fuzzy_content.count(fuzzy_old)


def _apply_replacements(content: str, replacements: list[dict[str, Any]]) -> str:
    """Apply from the end backwards so earlier offsets stay valid."""
    result = content
    for r in sorted(replacements, key=lambda x: x["index"], reverse=True):
        result = result[: r["index"]] + r["new_text"] + result[r["index"] + r["length"] :]
    return result


def _apply_replacements_preserving_unchanged_lines(
    original: str, base: str, replacements: list[dict[str, Any]]
) -> str:
    """On a fuzzy match, rewrite only the touched lines and keep the
    rest byte-identical.

    ``base`` is the normalized content and must have the same line
    count as ``original``.
    """
    original_lines = split_lines_with_endings(original)
    base_lines = split_lines_with_endings(base)
    if len(original_lines) != len(base_lines):
        return _apply_replacements(base, replacements)

    # Start/end offset of each line in base
    spans = []
    offset = 0
    for line in base_lines:
        spans.append({"start": offset, "end": offset + len(line)})
        offset = spans[-1]["end"]

    def line_range(start: int, end: int) -> tuple[int, int]:
        first = -1
        for i, sp in enumerate(spans):
            if start >= sp["start"] and start < sp["end"]:
                first = i
                break
        if first == -1:
            return (0, len(spans))
        last = first
        while last < len(spans) and spans[last]["end"] < end:
            last += 1
        return (first, min(last + 1, len(spans)))

    groups: list[dict[str, Any]] = []
    for r in sorted(replacements, key=lambda x: x["index"]):
        start, end = line_range(r["index"], r["index"] + r["length"])
        if groups and start < groups[-1]["end"]:
            groups[-1]["end"] = max(groups[-1]["end"], end)
            groups[-1]["reps"].append(r)
        else:
            groups.append({"start": start, "end": end, "reps": [r]})

    out = []
    cursor = 0
    for g in groups:
        out.extend(original_lines[cursor : g["start"]])
        chunk = base[spans[g["start"]]["start"] : spans[g["end"] - 1]["end"]]
        out.append(_apply_replacements(chunk, g["reps"]))
        cursor = g["end"]
    out.extend(original_lines[cursor:])
    return "".join(out)


def apply_edits(content: str, edits: list[dict[str, str]], path: str) -> tuple[str, str]:
    """Apply every edit and return ``(base_content, new_content)``.

    All oldText values match against **the same original content**;
    this is not incremental matching.
    """
    normalized_edits = [
        {
            "old_text": normalize_to_lf(e["old_text"]),
            "new_text": normalize_to_lf(e["new_text"]),
        }
        for e in edits
    ]

    for i, e in enumerate(normalized_edits):
        if not e["old_text"]:
            raise ValueError(
                f"oldText must not be empty (edits[{i}] in {path})."
            )

    # Probe against the original to decide whether fuzzy matching is needed
    matches = [_fuzzy_find(content, e["old_text"]) for e in normalized_edits]
    used_fuzzy = any(m["fuzzy"] for m in matches)
    base_for_match = normalize_for_fuzzy_match(content) if used_fuzzy else content

    matched: list[dict[str, Any]] = []
    for i, e in enumerate(normalized_edits):
        m = _fuzzy_find(base_for_match, e["old_text"])
        if not m["found"]:
            raise ValueError(
                f"Could not find oldText from edits[{i}] in {path}.\n"
                f"oldText must match the file exactly, including all "
                f"whitespace and newlines."
            )
        occurrences = _count_occurrences(base_for_match, e["old_text"])
        if occurrences > 1:
            raise ValueError(
                f"oldText from edits[{i}] occurs {occurrences} times in "
                f"{path} but must be unique.\n"
                f"Add more surrounding context to make it unique."
            )
        matched.append(
            {
                "index": m["index"],
                "length": m["length"],
                "new_text": e["new_text"],
                "edit_index": i,
            }
        )

    # Overlap detection
    matched.sort(key=lambda x: x["index"])
    for i in range(1, len(matched)):
        prev, cur = matched[i - 1], matched[i]
        if prev["index"] + prev["length"] > cur["index"]:
            raise ValueError(
                f"edits[{prev['edit_index']}] and edits[{cur['edit_index']}] "
                f"overlap in {path}.\n"
                f"Merge them into one edit, or target disjoint regions."
            )

    if used_fuzzy:
        new_content = _apply_replacements_preserving_unchanged_lines(
            content, base_for_match, matched
        )
    else:
        new_content = _apply_replacements(base_for_match, matched)

    if content == new_content:
        raise ValueError(
            f"No change was produced for {path}. "
            f"Check oldText / newText."
        )

    return content, new_content


# --------------------------------------------------------------------------
# Diff generation
# --------------------------------------------------------------------------
def generate_diff(old: str, new: str, context_lines: int = 4) -> tuple[str, int | None]:
    """Build a line-numbered diff, returning
    ``(diff_text, first_changed_line)``."""
    parts = difflib.SequenceMatcher(None, old.split("\n"), new.split("\n")).get_opcodes()
    old_lines = old.split("\n")
    new_lines = new.split("\n")
    width = len(str(max(len(old_lines), len(new_lines))))
    out: list[str] = []
    old_no = new_no = 1
    first_changed: int | None = None

    def fmt(num: int) -> str:
        return str(num).rjust(width)

    for tag, i1, i2, j1, j2 in parts:
        if tag == "equal":
            ctx = old_lines[i1:i2]
            if out:  # a change came before, so keep trailing context
                keep = ctx[-context_lines:]
                skipped = len(ctx) - len(keep)
                for line in keep:
                    out.append(f" {fmt(old_no)} {line}")
                    old_no += 1
                    new_no += 1
                if skipped:
                    out.append(f" {'':>{width}} ...")
                    old_no += skipped
                    new_no += skipped
            elif i2 < len(old_lines):
                # more changes follow, so keep leading context
                keep = ctx[:context_lines]
                skipped = len(ctx) - len(keep)
                for line in keep:
                    out.append(f" {fmt(old_no)} {line}")
                    old_no += 1
                    new_no += 1
                if skipped:
                    out.append(f" {'':>{width}} ...")
                    old_no += skipped
                    new_no += skipped
            continue

        if tag in ("replace", "delete"):
            if first_changed is None:
                first_changed = new_no
            for k in range(i1, i2):
                out.append(f"-{fmt(old_no)} {old_lines[k]}")
                old_no += 1
        if tag in ("replace", "insert"):
            if first_changed is None:
                first_changed = new_no
            for k in range(j1, j2):
                out.append(f"+{fmt(new_no)} {new_lines[k]}")
                new_no += 1

    return "\n".join(out), first_changed


def generate_unified_patch(path: str, old: str, new: str, context_lines: int = 4) -> str:
    """Standard unified diff (suitable for ``git apply``)."""
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=context_lines,
        )
    )


# --------------------------------------------------------------------------
# The tool
# --------------------------------------------------------------------------
@tool
def edit(
    path: str,
    edits: Any,
) -> str:
    """Edit a file by exact text replacement, one or many regions at a
    time.

    Each edit looks like ``{"oldText": "...", "newText": "..."}``.

    Rules:
    - ``oldText`` must appear **exactly once** in the file and must
      match it exactly, including indentation and newlines.
    - Every ``oldText`` matches **the same original file**, not the
      result of the previous edit.
    - Edits must not overlap; to change one region, merge them into a
      single edit.
    - Keep ``oldText`` as short as possible while still unique; do not
      paste large unrelated blocks.

    Args:
        path: File to edit (relative or absolute).
        edits: One or more ``{"oldText": ..., "newText": ...}``
            replacements.
    """
    normalized = normalize_edits(edits)
    if not normalized:
        raise ValueError(
            "edits must not be empty; provide at least one replacement."
        )

    abs_path = resolve_path(path)

    if not abs_path.exists():
        raise ValueError(f"Cannot edit {path}: file does not exist.")
    if abs_path.is_dir():
        raise ValueError(f"{path} is a directory, not a file.")

    with lock_for(abs_path):
        raw = read_text(abs_path)
        bom, text = split_bom(raw)
        ending = detect_line_ending(text)
        normalized_content = normalize_to_lf(text)

        base_content, new_content = apply_edits(normalized_content, normalized, path)

        final = bom + restore_line_endings(new_content, ending)
        write_text(abs_path, final, newline="")

    diff, first_changed = generate_diff(base_content, new_content)

    header = f"Successfully replaced {len(normalized)} block(s) in {path}."
    if first_changed is not None:
        header += f" (first change at line {first_changed})"
    return f"{header}\n\n{diff}"


#: Usage hints that can be folded into an agent's system prompt
EDIT_PROMPT_GUIDELINES = [
    "Use edit for targeted changes (every edits[].oldText must match exactly)",
    "When changing several separate places in one file, pass multiple "
    "edits[] in a single edit call rather than calling edit repeatedly",
    "Every edits[].oldText matches the original file, not the result of "
    "a previous edit. Never submit overlapping or nested edits",
    "Keep edits[].oldText short -- just enough to be unique. Do not paste "
    "large unrelated blocks",
]


__all__ = [
    "edit",
    "EDIT_PROMPT_GUIDELINES",
    "apply_edits",
    "generate_diff",
    "generate_unified_patch",
    "normalize_edits",
]
