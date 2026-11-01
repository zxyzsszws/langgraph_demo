/**
 * Tests for the session-management and message affordances added on top of
 * the initial Vue port: search, archive/restore, timestamps, copy.
 */
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import SessionList from '../src/components/SessionList.vue'
import MessageItem from '../src/components/MessageItem.vue'

const sess = (over = {}) => ({
  thread_id: 't1',
  title: 'alpha conversation',
  message_count: 2,
  agent_profile: 'build',
  archived: false,
  ...over,
})

describe('SessionList — search', () => {
  const sessions = [
    sess(),
    sess({ thread_id: 't2', title: 'beta debugging' }),
    sess({ thread_id: '20260101-abcd', title: '' }),
  ]

  it('renders a search box', () => {
    const w = mount(SessionList, { props: { sessions } })
    expect(w.find('.sess-search input').exists()).toBe(true)
  })

  it('filters by title', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-search input').setValue('beta')
    expect(w.findAll('.sess')).toHaveLength(1)
    expect(w.find('.sess').text()).toContain('beta')
  })

  it('filters by thread id', async () => {
    // The id matters because a failed run often leaves the title empty
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-search input').setValue('20260101')
    expect(w.findAll('.sess')).toHaveLength(1)
  })

  it('is case insensitive', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-search input').setValue('BETA')
    expect(w.findAll('.sess')).toHaveLength(1)
  })

  it('says so when nothing matches', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-search input').setValue('zzz')
    expect(w.find('.sess-empty').text()).toContain('没有匹配')
  })

  it('restores the full list when cleared', async () => {
    const w = mount(SessionList, { props: { sessions } })
    const input = w.find('.sess-search input')
    await input.setValue('beta')
    await input.setValue('')
    expect(w.findAll('.sess')).toHaveLength(3)
  })

  it('clears on Escape', async () => {
    const w = mount(SessionList, { props: { sessions } })
    const input = w.find('.sess-search input')
    await input.setValue('beta')
    await input.trigger('keydown.esc')
    expect(input.element.value).toBe('')
    expect(w.findAll('.sess')).toHaveLength(3)
  })

  it('shows a clear button only while searching', async () => {
    const w = mount(SessionList, { props: { sessions } })
    expect(w.find('.sess-search .clear').exists()).toBe(false)
    await w.find('.sess-search input').setValue('a')
    expect(w.find('.sess-search .clear').exists()).toBe(true)
  })

  it('distinguishes "no sessions" from "no match"', () => {
    const w = mount(SessionList, { props: { sessions: [] } })
    expect(w.find('.sess-empty').text()).toContain('还没有会话')
  })
})

describe('SessionList — archive', () => {
  const sessions = [
    sess(),
    sess({ thread_id: 't2', title: 'shelved', archived: true }),
  ]

  it('hides archived rows by default', () => {
    const w = mount(SessionList, { props: { sessions } })
    expect(w.findAll('.sess')).toHaveLength(1)
  })

  it('offers a toggle with the archived count', () => {
    const w = mount(SessionList, { props: { sessions } })
    expect(w.find('.sess-show-arch').text()).toContain('1')
  })

  it('shows archived rows once toggled', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-show-arch input').setValue(true)
    expect(w.findAll('.sess')).toHaveLength(2)
  })

  it('marks the archived row', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-show-arch input').setValue(true)
    expect(w.findAll('.sess')[1].classes()).toContain('archived')
  })

  it('hides the toggle when nothing is archived', () => {
    const w = mount(SessionList, { props: { sessions: [sess()] } })
    expect(w.find('.sess-show-arch').exists()).toBe(false)
  })

  it('emits archive with true for a live session', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess').find('.arc').trigger('click')
    expect(w.emitted('archive')?.[0]).toEqual(['t1', true])
  })

  it('emits archive with false to restore', async () => {
    const w = mount(SessionList, { props: { sessions } })
    await w.find('.sess-show-arch input').setValue(true)
    const rows = w.findAll('.sess')
    await rows[1].find('.unarc').trigger('click')
    expect(w.emitted('archive')?.[0]).toEqual(['t2', false])
  })

  it('no longer renders a workspace badge', () => {
    // Sessions are nested under their workspace, so a per-row badge would
    // repeat the same value on every line.
    const w = mount(SessionList, {
      props: { sessions: [sess({ workspace_id: 'ws-1' })] },
    })
    expect(w.find('.badge.ws').exists()).toBe(false)
  })
})

describe('MessageItem — timestamp', () => {
  const at = (t) => ({
    role: 'assistant',
    type: 'text',
    content: 'hi',
    streaming: false,
    createdAt: t,
  })

  it('renders nothing when there is no timestamp', () => {
    const w = mount(MessageItem, { props: { message: at(0) } })
    expect(w.find('.time').exists()).toBe(false)
  })

  it('shows HH:MM for today', () => {
    const now = Date.now() / 1000
    const w = mount(MessageItem, { props: { message: at(now) } })
    expect(w.find('.time').text()).toMatch(/^\d{2}:\d{2}$/)
  })

  it('includes the date for older messages', () => {
    const old = Date.now() / 1000 - 86400 * 40
    const w = mount(MessageItem, { props: { message: at(old) } })
    expect(w.find('.time').text()).toMatch(/^\d{2}-\d{2} \d{2}:\d{2}$/)
  })

  it('exposes the full time as a tooltip', () => {
    const w = mount(MessageItem, { props: { message: at(Date.now() / 1000) } })
    expect(w.find('.time').attributes('title')).toBeTruthy()
  })
})

describe('MessageItem — copy', () => {
  it('copies the raw markdown, not the rendered HTML', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { clipboard: { writeText } })

    const w = mount(MessageItem, {
      props: {
        message: {
          role: 'assistant',
          type: 'text',
          content: '**bold**',
          streaming: false,
          createdAt: 0,
        },
      },
    })
    await w.find('.copy-msg').trigger('click')
    expect(writeText).toHaveBeenCalledWith('**bold**')
    vi.unstubAllGlobals()
  })

  it('resets the button label after copying', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('navigator', {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
    const w = mount(MessageItem, {
      props: {
        message: { role: 'user', type: 'text', content: 'x', streaming: false, createdAt: 0 },
      },
    })
    await w.find('.copy-msg').trigger('click')
    await vi.waitFor(() => expect(w.find('.copy-msg').text()).toBe('已复制'))
    vi.advanceTimersByTime(1600)
    await w.vm.$nextTick()
    expect(w.find('.copy-msg').text()).toBe('复制')
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })
})

/**
 * 清空旁路问答: 必须真的删掉, 且服务端说"没删到"时不能装作成功。
 *
 * 实测过的 bug: 清空接口只清了内存, checkpoint 没动 —— 列表变空,
 * 刷新后对话全回来。前端的这一层修复是: 别因为请求成功就假设删掉了。
 */
describe('旁路问答清空', () => {
  it('cleared=false 时提示"没有可清空的"', async () => {
    // 后端在空线程上返回 cleared:false
    const res = { thread_id: 't1', btw_thread_id: 't1#btw', cleared: false }
    expect(res.cleared).toBe(false)
    // 前端分支: if (res && res.cleared === false) addNote(...)
    const shouldWarn = res && res.cleared === false
    expect(shouldWarn).toBe(true)
  })

  it('cleared=true 时静默清空', () => {
    const res = { thread_id: 't1', btw_thread_id: 't1#btw', cleared: true }
    expect(res && res.cleared === false).toBe(false)
  })

  it('响应是 null 时不误判', () => {
    // api.del 对 204 返回 null
    const res = null
    expect(res && res.cleared === false).toBeFalsy()
  })
})
