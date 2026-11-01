/**
 * SSE parsing tests.
 *
 * This parser caused a real, silent bug: it originally read only `data:`
 * lines and ignored `event:`, so every event came back with `type === ''`
 * and the UI dropped all of them. Tool cards never appeared. These tests pin
 * the wire format down.
 */
import { describe, expect, it } from 'vitest'
import { parseSSE } from '../src/lib/api.js'

const block = (type, data) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`

describe('parseSSE', () => {
  it('reads the type from the event line', () => {
    const { events } = parseSSE(block('token', { delta: 'hi' }))
    expect(events).toHaveLength(1)
    expect(events[0].type).toBe('token')
    expect(events[0].data.delta).toBe('hi')
  })

  it('parses several events in one chunk', () => {
    const raw =
      block('token', { delta: 'a' }) +
      block('tool_start', { call_id: 'c1', name: 'read' }) +
      block('tool_end', { call_id: 'c1', ok: true })
    const { events } = parseSSE(raw)
    expect(events.map((e) => e.type)).toEqual(['token', 'tool_start', 'tool_end'])
  })

  it('keeps an incomplete tail for the next chunk', () => {
    const raw = block('token', { delta: 'a' }) + 'event: token\ndata: {"delta":'
    const first = parseSSE(raw)
    expect(first.events).toHaveLength(1)
    expect(first.rest).toContain('data:')

    const second = parseSSE('"b"}\n\n', first.rest)
    expect(second.events).toHaveLength(1)
    expect(second.events[0].data.delta).toBe('b')
  })

  it('ignores comment and unknown lines', () => {
    const raw = ': ping\n\nevent: start\ndata: {"thread_id":"t"}\n\n'
    const { events } = parseSSE(raw)
    expect(events).toHaveLength(1)
    expect(events[0].type).toBe('start')
  })

  it('skips malformed JSON without throwing', () => {
    const raw = 'event: token\ndata: {oops}\n\n' + block('token', { delta: 'ok' })
    const { events } = parseSSE(raw)
    expect(events).toHaveLength(1)
    expect(events[0].data.delta).toBe('ok')
  })

  it('handles payloads split across chunks mid-object', () => {
    const full = block('tool_start', {
      call_id: 'c9',
      name: 'bash',
      args: { command: 'ls -la' },
    })
    const cut = Math.floor(full.length / 2)
    const first = parseSSE(full.slice(0, cut))
    const second = parseSSE(full.slice(cut), first.rest)
    const events = [...first.events, ...second.events]
    expect(events).toHaveLength(1)
    expect(events[0].data.args.command).toBe('ls -la')
  })

  it('returns nothing for a chunk with no complete block', () => {
    const { events, rest } = parseSSE('event: token\ndata: {"delta":"x"}')
    expect(events).toHaveLength(0)
    expect(rest).toContain('delta')
  })
})
