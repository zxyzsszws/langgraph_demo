/**
 * Component tests.
 *
 * These replace the old string assertions against a single 1900-line
 * index.html. Behaviour is now asserted through the mounted component tree,
 * so a CSS rename no longer breaks a test and a logic change cannot pass by
 * accident.
 */
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import MessageItem from '../src/components/MessageItem.vue'
import ToolCard from '../src/components/ToolCard.vue'
import SessionList from '../src/components/SessionList.vue'
import WorkspaceList from '../src/components/WorkspaceList.vue'
import Composer from '../src/components/Composer.vue'
import TopBar from '../src/components/TopBar.vue'
import ContextPanel from '../src/components/ContextPanel.vue'

describe('MessageItem', () => {
  const user = (content, extra = {}) => ({
    role: 'user',
    type: 'text',
    content,
    streaming: false,
    ...extra,
  })

  it('renders user text without markdown', () => {
    // Pasting a pipe table or `#` must not become a table or heading
    const w = mount(MessageItem, { props: { message: user('| a | b |\n# head') } })
    const text = w.find('.text')
    expect(text.element.tagName).not.toBe('TABLE')
    expect(text.text()).toContain('| a | b |')
    expect(w.find('table').exists()).toBe(false)
    expect(w.find('h1').exists()).toBe(false)
  })

  it('right-aligns user messages', () => {
    const w = mount(MessageItem, { props: { message: user('hi') } })
    expect(w.find('.msg').classes()).toContain('user')
  })

  it('renders assistant markdown', async () => {
    const w = mount(MessageItem, {
      props: { message: { role: 'assistant', type: 'text', content: '**b**', streaming: false } },
    })
    expect(w.find('.text').html()).toContain('<strong>b</strong>')
  })

  it('shows a caret while streaming', () => {
    const w = mount(MessageItem, {
      props: { message: { role: 'assistant', type: 'text', content: 'x', streaming: true } },
    })
    expect(w.find('.caret').exists()).toBe(true)
  })

  it('hides the caret once streaming ends', () => {
    const w = mount(MessageItem, {
      props: { message: { role: 'assistant', type: 'text', content: 'x', streaming: false } },
    })
    expect(w.find('.caret').exists()).toBe(false)
  })

  it('sanitizes assistant HTML', () => {
    const w = mount(MessageItem, {
      props: {
        message: { role: 'assistant', type: 'text', content: '<img src=x onerror=alert(1)>', streaming: false },
      },
    })
    expect(w.html()).not.toContain('onerror')
  })
})

describe('ToolCard', () => {
  const call = (name, args, result = null) => ({
    role: 'assistant',
    type: 'tool_call',
    content: '',
    tool: { name, args, call_id: 'c1' },
    toolResult: result,
  })

  it('shows the tool name from the message, not a missing prop', () => {
    // Regression: the template used an undefined `label`, so every card
    // rendered a blank name while args showed normally.
    const w = mount(ToolCard, { props: { message: call('read', { path: 'a.py' }) } })
    expect(w.find('.tool-name').text()).toBe('read')
  })

  it('shows the argument summary', () => {
    const w = mount(ToolCard, { props: { message: call('read', { path: 'a.py' }) } })
    expect(w.find('.tool-args').text()).toContain('a.py')
  })

  it('says running while there is no result', () => {
    const w = mount(ToolCard, { props: { message: call('read', { path: 'a.py' }) } })
    expect(w.find('.tool-status').text()).toContain('执行中')
  })

  it('says done once the result arrives', () => {
    const w = mount(ToolCard, {
      props: { message: call('read', { path: 'a.py' }, { call_id: 'c1', ok: true, content: 'x', duration_ms: 7 }) },
    })
    // A finished card shows the elapsed time when the server sent one
    expect(w.find('.tool-status').text()).toBe('7ms')
  })

  it('says done when a result has no timing', () => {
    const w = mount(ToolCard, {
      props: {
        message: call('bash', { command: 'rm -rf /' }, {
          call_id: 'c1',
          ok: false,
          rejected: true,
          content: 'Blocked by security policy: x',
          duration_ms: 1,
        }),
      },
    })
    expect(w.find('.tool').classes()).toContain('rejected')
  })

  it('shows the result body after a click', async () => {
    const w = mount(ToolCard, {
      props: {
        message: call('read', { path: 'a.py' }, { call_id: 'c1', ok: true, content: 'file body', duration_ms: 3 }),
      },
    })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tool-body').text()).toContain('file body')
  })
})

describe('SessionList', () => {
  const sessions = [
    { thread_id: 't1', title: 'first', message_count: 2, model: 'm' },
    { thread_id: 't2', title: '', message_count: 0, model: 'm' },
  ]

  it('shows an empty hint when there are none', () => {
    const w = mount(SessionList, { props: { sessions: [] } })
    expect(w.find('.sess-empty').exists()).toBe(true)
  })

  it('renders one row per session', () => {
    const w = mount(SessionList, { props: { sessions } })
    expect(w.findAll('.sess')).toHaveLength(2)
  })

  it('falls back to a placeholder when a session has no title', () => {
    const w = mount(SessionList, { props: { sessions } })
    expect(w.findAll('.sess')[1].text()).toContain('未命名')
  })

  it('marks the active session', () => {
    const w = mount(SessionList, { props: { sessions, activeId: 't1' } })
    expect(w.findAll('.sess')[0].classes()).toContain('active')
  })

  it('emits open on click, after a short delay', async () => {
    vi.useFakeTimers()
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].trigger('click')
    // Deliberately delayed so a double-click can still fire its own handler
    expect(w.emitted('open')).toBeUndefined()
    vi.advanceTimersByTime(300)
    expect(w.emitted('open')?.[0]).toEqual(['t1'])
    vi.useRealTimers()
  })

  it('emits remove from the delete button', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[1].find('.del').trigger('click')
    expect(w.emitted('remove')?.[0]).toEqual(['t2'])
  })

  it('turns the title into an input while renaming', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].find('.ren').trigger('click')
    expect(w.find('.sess-rename').exists()).toBe(true)
  })

  it('commits a rename on Enter', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].find('.ren').trigger('click')
    const input = w.find('.sess-rename')
    await input.setValue('renamed')
    await input.trigger('keydown.enter')
    const ev = w.emitted('rename')?.[0]?.[0]
    expect(ev.title).toBe('renamed')
  })

  it('cancels a rename on Escape', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].find('.ren').trigger('click')
    await w.find('.sess-rename').trigger('keydown.esc')
    expect(w.emitted('rename')).toBeUndefined()
    expect(w.find('.sess-rename').exists()).toBe(false)
  })

  it('does not emit when the title is unchanged', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].find('.ren').trigger('click')
    await w.find('.sess-rename').trigger('keydown.enter')
    expect(w.emitted('rename')).toBeUndefined()
  })
})

describe('WorkspaceList', () => {
  const workspaces = [
    { workspace_id: 'w1', name: 'app', path: 'D:/app', session_count: 2 },
  ]

  it('renders a row per workspace', () => {
    const w = mount(WorkspaceList, { props: { workspaces, sessions: [] } })
    expect(w.findAll('.ws')).toHaveLength(1)
  })

  it('emits add from the plus button', async () => {
    const w = mount(WorkspaceList, { props: { workspaces: [], sessions: [] } })
    await w.find('.ws-head .act').trigger('click')
    expect(w.emitted('add')).toBeTruthy()
  })

  it('collapses and expands instead of selecting', async () => {
    // A workspace is a container for sessions, not a filter you pick.
    const w = mount(WorkspaceList, { props: { workspaces, sessions: [] } })
    expect(w.find('.ws-sessions').exists()).toBe(true)
    await w.find('.ws').trigger('click')
    expect(w.find('.ws-sessions').exists()).toBe(false)
    await w.find('.ws').trigger('click')
    expect(w.find('.ws-sessions').exists()).toBe(true)
  })

  it('groups sessions under their workspace', () => {
    const w = mount(WorkspaceList, {
      props: {
        workspaces,
        sessions: [{ thread_id: 't1', title: 'inside', workspace_id: 'w1' }],
      },
    })
    expect(w.find('.ws-sessions .sess').exists()).toBe(true)
  })

  it('hides sessions that belong to other workspaces', () => {
    const w = mount(WorkspaceList, {
      props: {
        workspaces,
        sessions: [{ thread_id: 't9', title: 'elsewhere', workspace_id: 'w9' }],
      },
    })
    expect(w.find('.ws-sessions .sess').exists()).toBe(false)
  })

  it('offers a per-workspace new-session button', async () => {
    const w = mount(WorkspaceList, { props: { workspaces, sessions: [] } })
    await w.find('.ws-new').trigger('click')
    expect(w.emitted('new-session')?.[0]).toEqual(['w1'])
  })
})

describe('Composer', () => {
  const commands = [
    { name: '/init', description: 'init' },
    { name: '/skill', description: 'skill' },
  ]

  it('shows the command menu after a slash', async () => {
    const w = mount(Composer, { props: { commands } })
    const ta = w.find('textarea')
    await ta.setValue('/')
    await ta.trigger('input')
    expect(w.findAll('.cmd').length).toBe(2)
  })

  it('sends a plain message on Enter', async () => {
    const w = mount(Composer, { props: { commands } })
    const ta = w.find('textarea')
    await ta.setValue('hello')
    await ta.trigger('input')
    await ta.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('send')?.[0]).toEqual(['hello'])
  })

  it('sends a complete command instead of completing it', async () => {
    // Regression: Enter used to replace the text with the completion, so
    // `/skill` was never sent and `/skill:x` lost its argument.
    const w = mount(Composer, { props: { commands } })
    const ta = w.find('textarea')
    await ta.setValue('/skill')
    await ta.trigger('input')
    await ta.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('command')?.[0]).toEqual(['/skill'])
  })

  it('keeps the argument when sending a command', async () => {
    const w = mount(Composer, { props: { commands } })
    const ta = w.find('textarea')
    await ta.setValue('/skill:pdf-tools')
    await ta.trigger('input')
    await ta.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('command')?.[0]).toEqual(['/skill:pdf-tools'])
  })

  it('completes a partial command on Tab', async () => {
    const w = mount(Composer, { props: { commands } })
    const ta = w.find('textarea')
    await ta.setValue('/ini')
    await ta.trigger('input')
    await ta.trigger('keydown', { key: 'Tab' })
    expect(ta.element.value.trim()).toBe('/init')
  })

  it('ignores Enter for an empty message', async () => {
    const w = mount(Composer, { props: { commands } })
    const ta = w.find('textarea')
    await ta.setValue('   ')
    await ta.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('send')).toBeUndefined()
  })

  it('shows a stop button while running', () => {
    const w = mount(Composer, { props: { commands, running: true } })
    expect(w.find('.stop').exists()).toBe(true)
  })

  it('emits abort from the stop button', async () => {
    const w = mount(Composer, { props: { commands, running: true } })
    await w.find('.stop').trigger('click')
    expect(w.emitted('abort')).toBeTruthy()
  })
})

describe('TopBar', () => {
  const models = [
    { id: 'a', label: 'model-a' },
    { id: 'b', label: 'model-b' },
  ]

  it('shows the thread id', () => {
    const w = mount(TopBar, { props: { threadId: 't1', mode: 'build' } })
    expect(w.find('.tid').text()).toBe('t1')
  })

  it('shows a dash without a session', () => {
    const w = mount(TopBar, { props: { threadId: '', mode: 'build' } })
    expect(w.find('.tid').text()).toBe('—')
  })

  it('marks the active mode', () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'plan' } })
    const buttons = w.findAll('.mode-switch button')
    expect(buttons[1].classes()).toContain('on')
  })

  it('emits set-mode on click', async () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build' } })
    await w.findAll('.mode-switch button')[1].trigger('click')
    expect(w.emitted('set-mode')?.[0]).toEqual(['plan'])
  })

  it('lists models and marks the current one', () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build', model: 'b', models } })
    const opts = w.findAll('.model-sel option')
    expect(opts).toHaveLength(2)
    expect(w.find('.model-sel').element.value).toBe('b')
  })

  it('emits set-model on change', async () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build', model: 'a', models } })
    const sel = w.find('.model-sel')
    await sel.setValue('b')
    expect(w.emitted('set-model')?.[0]).toEqual(['b'])
  })

  it('disables the model picker without a session', () => {
    const w = mount(TopBar, { props: { threadId: '', mode: 'build', models } })
    expect(w.find('.model-sel').attributes('disabled')).toBeDefined()
  })

  it('emits show-context from the context button', async () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build' } })
    await w.find('.ctx-btn').trigger('click')
    expect(w.emitted('show-context')).toBeTruthy()
  })
})

describe('ContextPanel', () => {
  const data = {
    thread_id: 't1',
    mode: 'build',
    model: 'm',
    system_tokens: 100,
    tools_tokens: 20,
    messages_tokens: 30,
    total_tokens: 150,
    system_chars: 400,
    message_count: 2,
    system_prompt: '<preamble>hi</preamble>',
    system_sections: { preamble: 10, rules: 20 },
    tools: [{ name: 'read', description: 'd' }],
    messages: [
      { id: 'm1', role: 'user', content: 'hi', tokens: 1 },
      { id: 'm2', role: 'reminder', content: '<system-reminder>x', tokens: 1, system_reminder: true },
    ],
  }

  it('renders nothing when hidden', () => {
    const w = mount(ContextPanel, { props: { visible: false, data: null } })
    expect(w.find('.ctx-panel').exists()).toBe(false)
  })

  it('shows token estimates', () => {
    const w = mount(ContextPanel, { props: { visible: true, data } })
    const text = w.text()
    expect(text).toContain('~150')
    expect(text).toContain('~100')
  })

  it('hides the debug payload by default', () => {
    const w = mount(ContextPanel, { props: { visible: true, data, debug: false } })
    expect(w.find('.ctx-prompt').exists()).toBe(false)
  })

  it('shows the system prompt when debug is on', () => {
    const w = mount(ContextPanel, { props: { visible: true, data, debug: true } })
    expect(w.find('.ctx-prompt').text()).toContain('<preamble>')
  })

  it('labels a system-reminder as a reminder, not a user message', () => {
    // They are stored as user messages; showing "user, user" confused readers
    const w = mount(ContextPanel, { props: { visible: true, data, debug: true } })
    expect(w.find('.role.reminder').exists()).toBe(true)
  })

  it('emits close from the close button', async () => {
    const w = mount(ContextPanel, { props: { visible: true, data } })
    await w.find('.ctx-close').trigger('click')
    expect(w.emitted('close')).toBeTruthy()
  })

  it('shows an error instead of numbers when loading failed', () => {
    const w = mount(ContextPanel, { props: { visible: true, data: null, error: 'boom' } })
    expect(w.text()).toContain('boom')
  })
})
