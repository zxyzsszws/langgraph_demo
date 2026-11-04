# AGENTS.md

Project guide for AI assistants. Keep this content **stable** (no timestamps,
no random values): it is injected into the system prompt, so any change breaks
the prompt cache prefix.

## Project layout

Two **independent** subprojects sharing one `.venv/`:

- `anvil/` -- a coding agent (Python package)
  - `config/` -- configuration (Settings + `~/.anvil/settings.json`)
  - `context/` -- system prompt concerns (prompt / AGENTS.md / skills)
  - `store/` -- session and checkpoint storage (SQLite)
  - `agents/` `middleware/` `tools/` `commands/` -- agent core
  - `search/` -- web search providers, retriever, page fetch
  - `subagents/` -- subagent definitions, registry, result, budget, runner
  - `api/` -- business service layer (no web framework dependency)
  - `server/` -- HTTP/SSE protocol layer (FastAPI)
  - `cli/` -- command-line entry points
  - `desktop/` -- web frontend (Vue 3, built with vue-cli)
    - `anvil/desktop/web/` -- Vue sources; `npm run build` outputs to `static/`
    - `anvil/desktop/static/` -- **build output, committed** so clone-and-run works
    - `anvil/desktop/docs/` -- API documentation
  - `docs/` -- design documents and measurements
- `report_agent/` -- LangGraph research-to-report workflow (Python package with
  its own tests and dependencies)
- `tests/` -- pytest tests for anvil

`report_agent/` is a self-contained subproject: all of its code, tests,
dependencies, and debugging artifacts live inside its own directory and it can
be relocated as a whole.

## Common commands

1. Run anvil tests: `pytest tests/ -q` (809 tests)
2. Run report tests: `pytest report_agent/tests/ -q` (50 tests)
3. Run the agent: `python -m anvil "your question"`
4. Read-only exploration: `python -m anvil --plan "your question"`
5. Sessions: `--sessions` to list / `--resume <id>` to continue / no argument
   enters interactive mode
6. Start the web UI: `python -m anvil server` (defaults to 127.0.0.1:8010)
7. Skills: `/skill` to list / `/skill:<name>` to load (place at
   `<cwd>/.anvil/skills/<name>/SKILL.md`)
8. Subagents: `/subagents` to list (place at
   `<cwd>/.anvil/subagents/<name>.md`)
9. Settings: `--settings` to inspect / `--init-settings` to generate a template
   / `--models` to list models

The two test directories contain **files with the same names**, so pytest must
be invoked on them separately; otherwise the module name collision causes tests
to be silently skipped during collection.

## Conventions

- Python 3.12; on Windows use `.venv/Scripts/python.exe`
- Pass `-X utf8` and `PYTHONIOENCODING=utf-8` to avoid encoding problems
- Prefer Git Bash; fall back to PowerShell/cmd
- The system prompt must be byte-for-byte constant -- changing any section
  cascades into a full prompt cache invalidation (see
  `anvil/docs/prompt-cache.md`)
- Configuration precedence: environment variable > `~/.anvil/settings.json` >
  code default. The model name must never appear in the system prompt
  (switching models would break the cache)
- Design documents live under each project's `docs/`; see the index at
  `anvil/docs/README.md`
- Everything that reaches the model -- tool descriptions, tool result text,
  guard rejections, mode reminders -- is written in English. Keep it that way:
  mixed-language context degrades instruction following.
- Search hits without a URL are dropped: a result with no source cannot be
  cited. The `web_search` / `fetch_url` tools are bound in `api_tools` for
  every agent (never trimmed); permission lives in the guard only. See
  `anvil/docs/search.md`.
- A subagent's `tools` whitelist that is omitted means **no tools at all**
  (fail-closed) -- deliberately unlike Claude Code, which inherits the
  parent's tools. The subagent's system prompt stays byte-identical to the
  parent's; only `allowed_tools` narrows. See `anvil/docs/subagents.md`.
- The `subagent` tool needs the `ToolRuntime[SubagentContext, Any]`
  annotation: `runtime: Any` is not injected and leaks into the model's
  schema. See `anvil/docs/subagents.md` section 4.1.
- Derived threads (`#btw`, `#sub-*`) must use the same cwd as their parent
  session: resolve it with `cwd_for(workspace_id)`, never `self.cwd` (the
  process cwd). See `anvil/docs/workspace.md`.
