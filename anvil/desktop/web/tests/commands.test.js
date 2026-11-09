/**
 * Command-line helper tests.
 *
 * The slash-command rules encode two fixes that keep coming back:
 * - `/skill:pdf-tools` must complete as `/skill`, keeping the argument
 * - typing a known command name and pressing Enter must send it, not
 *   replace the text with a completion
 */
import { describe, expect, it } from 'vitest'
import {
  commandName,
  isCommandLine,
  isKnownCommand,
  matchCommands,
  needsCompletion,
} from '../src/lib/commands.js'

const cmds = [
  { name: '/compact', description: '压缩会话历史' },
  { name: '/init', description: '生成 AGENTS.md' },
  { name: '/skill', description: '加载技能' },
  { name: '/skills', description: '列出技能' },
]

const names = cmds.map((c) => c.name)

describe('commandName', () => {
  it('keeps the leading slash', () => {
    expect(commandName('/skill')).toBe('/skill')
  })

  it('strips the argument but keeps the command', () => {
    expect(commandName('/skill:pdf-tools')).toBe('/skill')
  })

  it('stops at whitespace', () => {
    expect(commandName('/skill pdf')).toBe('/skill')
  })

  it('returns the word itself for plain text', () => {
    // commandName does not validate the leading slash; isCommandLine does
    expect(commandName('hello')).toBe('hello')
  })
})

describe('isCommandLine', () => {
  it('accepts a leading slash', () => {
    expect(isCommandLine('/init')).toBe(true)
  })

  it('rejects plain text', () => {
    expect(isCommandLine('init')).toBe(false)
  })

  it('accepts a bare slash, which opens the full menu', () => {
    expect(isCommandLine('/')).toBe(true)
  })

  it('rejects null', () => {
    expect(isCommandLine(null)).toBe(false)
  })
})

describe('isKnownCommand', () => {
  it('matches an exact name', () => {
    expect(isKnownCommand('/init', names)).toBe(true)
  })

  it('matches a name with an argument', () => {
    expect(isKnownCommand('/skill:pdf-tools', names)).toBe(true)
  })

  it('rejects an unknown name', () => {
    expect(isKnownCommand('/nope', names)).toBe(false)
  })

  it('accepts a command that has arguments', () => {
    // `/compact --status` is a complete line, not a partial name. Treating it
    // as incomplete made Enter run completion instead of executing, so the
    // flag was silently eaten.
    expect(isKnownCommand('/compact --status', names)).toBe(true)
    expect(isKnownCommand('/init --force', names)).toBe(true)
    expect(isKnownCommand('/init   --dry-run  ', names)).toBe(true)
  })

  it('rejects text that starts with a known name but is not one', () => {
    expect(isKnownCommand('/nope --status', names)).toBe(false)
  })
})

describe('needsCompletion', () => {
  it('is false for a known command, so Enter sends it', () => {
    expect(needsCompletion('/skill', names)).toBe(false)
    expect(needsCompletion('/skill:pdf-tools', names)).toBe(false)
  })

  it('is true for a partial name', () => {
    expect(needsCompletion('/ski', names)).toBe(true)
  })

  it('is false once arguments are typed', () => {
    expect(needsCompletion('/compact --status', names)).toBe(false)
    expect(needsCompletion('/init --force', names)).toBe(false)
  })
})

describe('matchCommands', () => {
  it('lists everything for a bare slash', () => {
    expect(matchCommands('/', cmds)).toHaveLength(4)
  })

  it('filters by prefix', () => {
    const got = matchCommands('/skill', cmds).map((c) => c.name)
    expect(got).toEqual(['/skill', '/skills'])
  })

  it('matches on the name, not the argument', () => {
    const got = matchCommands('/skill:pdf-tools', cmds).map((c) => c.name)
    expect(got).toEqual(['/skill', '/skills'])
  })

  it('is empty for plain text', () => {
    expect(matchCommands('hello', cmds)).toEqual([])
  })

  it('is empty when nothing matches', () => {
    expect(matchCommands('/zzz', cmds)).toEqual([])
  })

  it('is empty once arguments are typed', () => {
    // The popup would cover the input while flags are being typed, and the
    // name is settled at that point anyway.
    expect(matchCommands('/compact --status', cmds)).toEqual([])
    expect(matchCommands('/init --force', cmds)).toEqual([])
  })
})
