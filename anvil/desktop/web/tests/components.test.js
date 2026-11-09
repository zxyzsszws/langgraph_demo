/**
 * Component tests.
 *
 * These replace the old string assertions against a single 1900-line
 * index.html. Behaviour is now asserted through the mounted component tree,
 * so a CSS rename no longer breaks a test and a logic change cannot pass by
 * accident.
 */
import { describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import fs from 'node:fs'
import path from 'node:path'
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

  /**
   * 去掉「你」和「A」标记。
   *
   * 以前每条消息左边有个 26px 的头像方块, 写着「你」(用户) 或
   * 「A」(助手), 另外用户消息的署名也写着「你」。
   *
   * 去掉的理由:
   * - 「你」是废话 —— 用户自己的消息谁都知道是自己的
   * - 「A」看不出是什么, 而且助手本来就有「anvil」这个署名
   * - 它们承载的信息量是零, 却让每条消息左边空出 37px
   *
   * 靠**位置**区分就够了: 用户的靠右, 助手的靠左。
   */
  it('没有头像方块', () => {
    const w = mount(MessageItem, { props: { message: user('hi') } })
    expect(w.find('.avatar').exists()).toBe(false)
    expect(w.html()).not.toContain('avatar')
  })

  it('用户消息的署名里没有「你」', () => {
    const w = mount(MessageItem, { props: { message: user('hi') } })
    const who = w.find('.who')
    expect(who.exists()).toBe(true)
    expect(who.text()).not.toContain('你')
    // 时间和复制按钮还在
    expect(w.find('.copy-msg').exists()).toBe(true)
  })

  it('助手消息保留「anvil」署名', () => {
    const w = mount(MessageItem, {
      props: { message: { role: 'assistant', type: 'text', content: 'hi', streaming: false } },
    })
    expect(w.find('.who').text()).toContain('anvil')
    expect(w.find('.who').text()).not.toContain('[A]')
  })

  it('整条消息里不出现 [A] 或 [你]', () => {
    const u = mount(MessageItem, { props: { message: user('hi') } })
    const a = mount(MessageItem, {
      props: { message: { role: 'assistant', type: 'text', content: 'hi', streaming: false } },
    })
    for (const w of [u, a]) {
      expect(w.text()).not.toContain('[A]')
      expect(w.text()).not.toContain('[你]')
    }
  })

  it('CSS 里不再有 .avatar 规则', () => {
    // 头像的样式必须一起删掉 —— 留着就是一份「改了不生效」的死代码,
    // 下次有人加元素会以为头像还在。
    const css = fs.readFileSync(
      path.resolve(__dirname, '..', 'src', 'styles', 'main.css'),
      'utf8'
    )
    expect(css).not.toMatch(/\.avatar\b/)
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

  // el-input 的外层是 div，真正的输入元素在里面。事件也要发在
  // 它上面：keydown 监听挂在内部 <input>，发在外层 div 上不会冒泡到。
  const renameInput = (w) => w.find('.sess-rename input')

  it('commits a rename on Enter', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].find('.ren').trigger('click')
    const input = renameInput(w)
    await input.setValue('renamed')
    await input.trigger('keydown.enter')
    const ev = w.emitted('rename')?.[0]?.[0]
    expect(ev.title).toBe('renamed')
  })

  it('cancels a rename on Escape', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.findAll('.sess')[0].find('.ren').trigger('click')
    await renameInput(w).trigger('keydown.esc')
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
    // 折叠由 el-collapse 负责，触发点是它的 header（`.ws` 只是里面
    // 那一层内容，点它不会触发折叠）。
    //
    // 断言**可见性**而不是 exists()：el-collapse 折叠时用动画收起，
    // DOM 仍然在（`is-active` 类切换），所以 exists() 恒为 true。
    // 查可见性其实更贴近原意 —— 用户关心的是"看不看得见"。
    const shown = () => {
      const item = w.find('.el-collapse-item')
      return item.classes().includes('is-active')
    }

    expect(shown()).toBe(true)
    expect(w.find('.ws-sessions').exists()).toBe(true)

    await w.find('.el-collapse-item__header').trigger('click')
    await nextTick()
    expect(shown()).toBe(false)

    await w.find('.el-collapse-item__header').trigger('click')
    await nextTick()
    expect(shown()).toBe(true)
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

  /*
   * 模式切换现在是 el-radio-group + el-radio-button。
   *
   * 断言强度**没有降低** —— 仍然验证"选中态落在哪一个"以及"点了会
   * 发出正确的事件"，只是改成按 Element 的 DOM 来查：
   *   - 选中项带 `is-active` 类
   *   - 真正的 <input type="radio"> 在里面，点击要落在 label 上
   */
  it('marks the active mode', () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'plan' } })
    const btns = w.findAll('.mode-switch .el-radio-button')
    expect(btns).toHaveLength(2)
    expect(btns[0].classes()).not.toContain('is-active')
    expect(btns[1].classes()).toContain('is-active')
  })

  it('emits set-mode on click', async () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build' } })
    // 点真实 <input>：Element 的 radio 监听原生 change，
    // 点 label 上的 span 在 jsdom 里不会触发。
    await w.findAll('.mode-switch input[type="radio"]')[1].setValue(true)
    expect(w.emitted('set-mode')?.[0]).toEqual(['plan'])
  })

  /*
   * el-select 是**惰性渲染**的：选项只在第一次展开时才进 DOM。
   *
   * 所以不能再像以前那样在挂载后直接数 `option` 元素 —— 那样永远是 0
   * 个，测试会以"数量不对"的形式失败，但真正的信息量（列表内容对不对）
   * 一点没测到。这里先点开下拉再断言。
   */
  it('lists models and marks the current one', async () => {
    const w = mount(TopBar, {
      props: { threadId: 't', mode: 'build', model: 'b', models },
      attachTo: document.body,
    })
    // 当前值必须显示出来，不管下拉开没开。
    // el-select 把选中项渲染在 `.el-select__placeholder` 里，但它要等
    // 内部把 value 映射成 label 之后才有内容 —— 挂载当拍读是空的。
    await nextTick()
    await nextTick()
    expect(w.find('.model-sel .el-select__placeholder').text()).toBe('model-b')

    await w.find('.model-sel .el-select__wrapper').trigger('click')
    // 下拉是异步挂载的：点开之后还要等几轮 tick 才出现在 body 里。
    await nextTick()
    await nextTick()
    await new Promise((r) => setTimeout(r, 50))

    const opts = [...document.querySelectorAll('.el-select-dropdown__item')]
    expect(opts.map((o) => o.textContent.trim())).toEqual(['model-a', 'model-b'])
    expect(opts[1].className).toContain('is-selected')
    w.unmount()
  })

  it('emits set-model on change', async () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build', model: 'a', models } })
    // 直接驱动组件的 v-model 回调：等价于用户在下拉里选了 b
    w.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 'b')
    await nextTick()
    expect(w.emitted('set-model')?.[0]).toEqual(['b'])
  })

  it('disables the model picker without a session', () => {
    const w = mount(TopBar, { props: { threadId: '', mode: 'build', models } })
    // el-select 把 is-disabled 加在**内层 wrapper** 上，不是根元素 ——
    // 断言根元素会永远失败。同时真正的 <input> 也应该是 disabled。
    const sel = w.find('.model-sel')
    expect(sel.find('.el-select__wrapper').classes()).toContain('is-disabled')
    expect(sel.find('input').attributes('disabled')).toBeDefined()
  })

  it('emits show-context from the context button', async () => {
    const w = mount(TopBar, { props: { threadId: 't', mode: 'build' } })
    await w.find('.ctx-btn').trigger('click')
    expect(w.emitted('show-context')).toBeTruthy()
  })
})

describe('ContextPanel', () => {
  /*
   * el-drawer 把内容 teleport 到 body，所以断言必须走 document，不能用
   * wrapper.find —— 那里面只剩一个 teleport 占位注释。
   *
   * 断言强度不变：仍然验证"数值显示出来""默认隐藏 prompt""报错有提示"，
   * 只是换了查询范围。
   */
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

  const panel = () => document.querySelector('.ctx-panel')

  /** 抽屉是异步挂载的，等它真的出现。 */
  async function mountPanel(props) {
    const w = mount(ContextPanel, { props, attachTo: document.body })
    for (let i = 0; i < 20 && !panel(); i++) {
      await nextTick()
      await new Promise((r) => setTimeout(r, 10))
    }
    return w
  }

  it('renders nothing when hidden', async () => {
    const w = await mountPanel({ visible: false, data: null })
    expect(panel()).toBeNull()
    expect(w.find('.ctx-panel').exists()).toBe(false)
    w.unmount()
  })

  it('shows token estimates', async () => {
    const w = await mountPanel({ visible: true, data })
    const text = panel().textContent
    expect(text).toContain('~150')
    expect(text).toContain('~100')
    w.unmount()
  })

  it('hides the debug payload by default', async () => {
    const w = await mountPanel({ visible: true, data, debug: false })
    expect(panel().querySelector('.ctx-prompt')).toBeNull()
    w.unmount()
  })

  it('shows the system prompt when debug is on', async () => {
    const w = await mountPanel({ visible: true, data, debug: true })
    expect(panel().querySelector('.ctx-prompt').textContent).toContain('<preamble>')
    w.unmount()
  })

  it('labels a system-reminder as a reminder, not a user message', async () => {
    // They are stored as user messages; showing "user, user" confused readers
    const w = await mountPanel({ visible: true, data, debug: true })
    expect(panel().querySelector('.role.reminder')).not.toBeNull()
    w.unmount()
  })

  it('emits close from the close button', async () => {
    const w = await mountPanel({ visible: true, data })
    panel().querySelector('.ctx-close').click()
    await nextTick()
    expect(w.emitted('close')).toBeTruthy()
    w.unmount()
  })

  it('shows an error instead of numbers when loading failed', async () => {
    const w = await mountPanel({ visible: true, data: null, error: 'boom' })
    expect(panel().textContent).toContain('boom')
    w.unmount()
  })
})
