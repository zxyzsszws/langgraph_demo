/**
 * Slash-command parsing.
 *
 * Two bugs are encoded as rules here, because both were subtle and both
 * produced confusing UI:
 *
 * 1. **`/skill:pdf-tools` has one command name (`/skill`) but keeps its
 *    argument.** Splitting on `:` and throwing away the rest made the command
 *    fire with no argument, so the user saw a list instead of their skill.
 * 2. **A complete command name must send on the first Enter.** The old
 *    autocomplete pre-selected the first match, so Enter only completed the
 *    text and never sent -- and it overwrote `/skill:pdf-tools` with `/skill `.
 */

/**
 * Command name of a composer line, including the leading slash.
 *
 * `"/skill:pdf-tools extra"` -> `"/skill"`
 */
export function commandName(text) {
  const first = String(text || '').trim().split(/\s+/)[0] || ''
  const colon = first.indexOf(':')
  return colon > 0 ? first.slice(0, colon) : first
}

/** True when the line starts with a slash. */
export function isCommandLine(text) {
  return String(text || '').trim().startsWith('/')
}

/**
 * True when the typed text already names a real command.
 *
 * Arguments do not make it unknown: `/compact --status` is a complete command
 * line, and treating it as incomplete made Enter swallow the flag by running
 * completion instead of executing -- so a command with arguments could never
 * be run in one keystroke.
 *
 * @param {string} text  current composer text
 * @param {string[]} names known command names, each with a leading slash
 */
export function isKnownCommand(text, names) {
  const raw = String(text || '').trim()
  if (!raw) return false
  const name = commandName(raw)
  return (names || []).includes(name)
}

/**
 * Whether pressing Enter should complete rather than send.
 *
 * A complete command executes immediately; only a partial prefix needs
 * completion. This is what makes `/skill:pdf-tools` + Enter actually run.
 */
export function needsCompletion(text, names) {
  return !isKnownCommand(text, names)
}

/**
 * Commands whose name starts with the given prefix, for the popup.
 *
 * Matching goes through `commandName` so `/skill:pdf` still offers `/skill`
 * instead of showing nothing.
 *
 * Once the line contains a space the command name is settled and the rest is
 * arguments -- showing the popup then just covers the input while the user is
 * typing flags.
 */
export function matchCommands(text, commands) {
  if (!isCommandLine(text)) return []
  if (/\s/.test(String(text || '').trim())) return []
  const name = commandName(text)
  if (!name) return commands || []
  return (commands || []).filter((c) => c.name.startsWith(name))
}
