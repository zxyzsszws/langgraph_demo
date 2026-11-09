---
name: pdf-tools
description: Extract text, tables, and metadata from PDF files. Use when reading, converting, splitting, or inspecting PDFs, or when a task involves .pdf inputs.
---

# PDF tools

Read `references/formats.md` before converting between formats.

## Reading

Prefer `scripts/extract.sh <file.pdf>` over ad-hoc one-liners — it handles
encrypted files and preserves table structure.

## Relative paths

Every path in this skill resolves against this skill's directory
(the parent of `SKILL.md`), not the project root.
