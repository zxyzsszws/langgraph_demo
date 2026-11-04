/**
 * 顶部提示条 (toast) 的行为。
 *
 * 背景
 * ====
 *
 * 提示条以前是聊天流里的一个 ``el-alert`` —— 插在消息**之间**。
 * 后果:
 *
 * 1. 提示出现在用户刚发的消息**下面**, 看起来像模型说的话。
 * 2. 对话长了要往下滚才看得到。
 * 3. 历史里永远留着 —— 十条提示就是十段空白。
 *
 * 现在它在**屏幕正上方**固定, 几秒后自己消失。
 *
 * 这几个测试守的是**位置**和**自动消失**这两条 —— 它们正是改版
 * 的目的, 也是最容易在后续重构里被悄悄弄丢的 (比如某次"顺手把
 * 提示条搬回聊天区")。
 *
 * 关于 teleport
 * ==============
 *
 * ``ToastHost`` 用 ``<teleport to="body">`` 把提示条挂到 body 上。
 * 测试里 ``teleport`` 被 stub 成**原地渲染**, 所以要用 ``w.find()``
 * 查, 不能用 ``document.querySelector()`` —— 后者查不到 (内容不在
 * document.body 里)。
 */
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import fs from 'node:fs'
import path from 'node:path'
import App from '../src/App.vue'
import ToastHost from '../src/components/ToastHost.vue'
import {
  createToasts,
  TOAST_TIMEOUT,
  TOAST_TIMEOUT_ERROR,
  TOAST_LARGE_THRESHOLD,
} from '../src/composables/useToasts'

const MAIN_CSS = fs.readFileSync(
  path.resolve(__dirname, '..', 'src', 'styles', 'main.css'),
  'utf8'
)

const jsonRes = (data) => ({ ok: true, status: 200, json: async () => data, text: async () => '' })

function mockApi({ commandReply = { handled: false } } = {}) {
  global.fetch = vi.fn(async (url) => {
    const u = String(url)
    if (u.includes('/api/commands')) return jsonRes(commandReply)
    if (u.includes('/api/skills')) return jsonRes({ skills: [] })
    if (u.includes('/api/models')) return jsonRes({ models: [] })
    if (u.includes('/api/modes')) return jsonRes({ modes: [] })
    if (u.includes('/api/tools')) return jsonRes({ tools: [] })
    if (u.includes('/api/workspaces')) return jsonRes({ workspaces: [] })
    if (u.includes('/api/sessions')) return jsonRes({ sessions: [] })
    if (u.includes('/api/health')) return jsonRes({ cwd: '/x' })
    return jsonRes({})
  })
}

async function mountApp() {
  const w = mount(App, { global: { stubs: { teleport: true } } })
  await flushPromises()
  await new Promise((r) => setTimeout(r, 50))
  await flushPromises()
  return w
}

/** 触发一条会报错的未知命令，弹出一条错误提示。 */
async function triggerErrorToast(w) {
  const composer = w.findComponent({ name: 'Composer' })
  await composer.vm.$emit('command', '/nonsense')
  await flushPromises()
}

/** 触发一条**正常**提示（命令成功输出）。 */
async function triggerInfoToast(w) {
  const composer = w.findComponent({ name: 'Composer' })
  await composer.vm.$emit('command', '/skill')
  await flushPromises()
}

describe('顶部提示条', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('提示不在聊天流里，而是浮在屏幕上方', async () => {
    mockApi({ commandReply: { handled: false } })
    const w = await mountApp()
    await triggerErrorToast(w)

    // 提示条容器存在
    expect(w.find('.toast-host').exists()).toBe(true)

    // 关键: 提示**不能**出现在聊天流内部
    const chat = w.find('#chat-inner')
    expect(chat.exists()).toBe(true)
    expect(chat.find('.sysnote').exists()).toBe(false)
  })

  it('提示容器固定在屏幕顶部', () => {
    // jsdom 没有布局引擎, getComputedStyle 拿不到外部样式表里的
    // position/top。所以直接读 CSS 源码 —— 这是"结构不变量"的
    // 正确测法 (跟 border-structure.test.js 同一思路)。
    const rule = MAIN_CSS.match(/\.toast-host\s*\{([^}]*)\}/)
    expect(rule).toBeTruthy()
    const body = rule[1]
    expect(body).toMatch(/position:\s*fixed/)
    expect(body).toMatch(/top:\s*[^;]+/)
    // z-index 必须高于抽屉/弹窗, 否则提示会被盖住
    const z = body.match(/z-index:\s*(\d+)/)
    expect(z).toBeTruthy()
    expect(Number(z[1])).toBeGreaterThan(100)
  })

  it('提示过一段时间自动消失', async () => {
    mockApi({ commandReply: { handled: true, output: '技能列表', exit_code: 0 } })
    const w = await mountApp()

    // 先用真时钟挂载 (mount 里有 setTimeout), 再切假时钟控制消失时机
    vi.useFakeTimers()
    await triggerInfoToast(w)

    expect(w.findAll('.toast-host .toast').length).toBeGreaterThan(0)

    vi.advanceTimersByTime(TOAST_TIMEOUT + 100)
    await flushPromises()

    expect(w.findAll('.toast-host .toast').length).toBe(0)
  })

  it('错误提示停留更久，但也会消失', async () => {
    mockApi({ commandReply: { handled: false } })
    const w = await mountApp()

    vi.useFakeTimers()
    await triggerErrorToast(w)

    expect(w.find('.toast-host .toast.error').exists()).toBe(true)

    // 普通超时还没到 —— 错误提示应该还在
    vi.advanceTimersByTime(TOAST_TIMEOUT + 100)
    await flushPromises()
    expect(w.findAll('.toast-host .toast').length).toBe(1)

    // 错误提示自己的超时到了才消失
    vi.advanceTimersByTime(TOAST_TIMEOUT_ERROR + 100)
    await flushPromises()
    expect(w.findAll('.toast-host .toast').length).toBe(0)
  })

  it('切换会话时清掉上一会话的提示', async () => {
    mockApi({ commandReply: { handled: false } })
    const w = await mountApp()

    await triggerErrorToast(w)
    expect(w.findAll('.toast-host .toast').length).toBeGreaterThan(0)

    await w.vm.openSession('other-thread')
    await flushPromises()

    expect(w.findAll('.toast-host .toast').length).toBe(0)
  })

  it('主对话的提示不再进入聊天流的消息列表', async () => {
    mockApi({ commandReply: { handled: false } })
    const w = await mountApp()
    await triggerErrorToast(w)

    // chat-inner 里既没有提示, 也没有多出消息气泡
    const chat = w.find('#chat-inner')
    expect(chat.find('.msg').exists()).toBe(false)
  })
})

describe('大块内容走弹窗而不是横幅', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('短提示走顶部横幅，不弹窗', async () => {
    mockApi({ commandReply: { handled: true, output: 'ok', exit_code: 0 } })
    const w = await mountApp()
    await triggerInfoToast(w)

    expect(w.findAll('.toast-host .toast').length).toBe(1)
    expect(w.find('.toast-body').exists()).toBe(false)
  })

  it('长输出改用弹窗，且不自动消失', async () => {
    const long = 'x'.repeat(TOAST_LARGE_THRESHOLD + 1)
    mockApi({ commandReply: { handled: true, output: long, exit_code: 0 } })
    const w = await mountApp()

    vi.useFakeTimers()
    await triggerInfoToast(w)

    // 不在顶部横幅里
    expect(w.findAll('.toast-host .toast').length).toBe(0)
    // 在弹窗里
    expect(w.find('.toast-body').exists()).toBe(true)
    expect(w.find('.toast-body').text()).toContain(long.slice(0, 40))

    // 大块内容不自动消失 —— 用户还没看完就没了比不显示更糟
    vi.advanceTimersByTime(TOAST_TIMEOUT_ERROR * 3)
    await flushPromises()
    expect(w.find('.toast-body').exists()).toBe(true)
  })

  it('弹窗正文保留换行并用等宽字体', () => {
    // jsdom 没有布局引擎, getComputedStyle 拿不到外部样式表里的
    // font-family。所以直接读 CSS 源码 —— 这是"结构不变量"的
    // 正确测法 (跟 border-structure.test.js 同一思路)。
    const rule = MAIN_CSS.match(/\.toast-body\s*\{([^}]*)\}/)
    expect(rule).toBeTruthy()
    const body = rule[1]
    // 命令输出是文本, 不是散文: 换行必须保留, 长行要折不能截断
    expect(body).toMatch(/white-space:\s*pre-wrap/)
    expect(body).toMatch(/font-family:\s*var\(--mono\)/)
    // 超过这个高度要能滚动
    expect(body).toMatch(/max-height:\s*\d+px/)
    expect(body).toMatch(/overflow:\s*auto/)
  })

  it('长内容的判定在推入时一次完成', () => {
    const s = createToasts()
    s.pushToast('短')
    s.pushToast('长'.repeat(TOAST_LARGE_THRESHOLD + 1))
    expect(s.toasts.value[0].large).toBe(false)
    expect(s.toasts.value[1].large).toBe(true)
  })

  it('阈值刚好卡在边界上', () => {
    const s = createToasts()
    s.pushToast('a'.repeat(TOAST_LARGE_THRESHOLD))
    expect(s.toasts.value[0].large).toBe(false)
    s.pushToast('a'.repeat(TOAST_LARGE_THRESHOLD + 1))
    expect(s.toasts.value[1].large).toBe(true)
  })

  it('短提示在前、长内容在后时, 弹窗显示的是长内容', async () => {
    // 回归测试: 曾经用**下标**记录当前显示的大块内容, 而 toasts 数组里
    // 混着短提示和大块内容 —— 下标 0 指向的可能是短提示, 于是弹窗里
    // 显示的是短提示的正文。改成用 id 之后就不会错位。
    const store = createToasts()
    const w = mount(ToastHost, {
      props: { store },
      global: { stubs: { teleport: true } },
    })

    // 先弹一条短的 (在数组里占 0 号位)
    store.pushToast('短提示')
    await flushPromises()
    expect(w.findAll('.toast-host .toast').length).toBe(1)
    expect(w.find('.toast-body').exists()).toBe(false)

    // 再弹一条长的
    store.pushToast('长内容'.repeat(TOAST_LARGE_THRESHOLD))
    await flushPromises()

    // 弹窗显示的是**长**内容, 不是那条短提示
    expect(w.find('.toast-body').exists()).toBe(true)
    expect(w.find('.toast-body').text()).toContain('长内容')
    expect(w.find('.toast-body').text()).not.toContain('短提示')
  })

  it('新的长内容顶掉旧的, store 里只留一条大块内容', () => {
    // 大块内容永远只有一条: 新来的把旧的顶掉。
    //
    // 为什么在 store 里做: 如果只是「同时只显示一条」, store 里会同时
    // 躺着好几条, 组件就得记住哪条显示过、哪条被关过 —— 关掉一条之后
    // 下一条会自己弹出来, 用户明明刚关掉又被弹一次。
    const s = createToasts()
    s.pushToast('第一条'.repeat(TOAST_LARGE_THRESHOLD))
    s.pushToast('第二条'.repeat(TOAST_LARGE_THRESHOLD))
    const larges = s.toasts.value.filter((t) => t.large)
    expect(larges).toHaveLength(1)
    expect(larges[0].text).toContain('第二条')
  })

  it('短提示不会被大块内容顶掉', () => {
    const s = createToasts()
    s.pushToast('短提示')
    s.pushToast('大块内容'.repeat(TOAST_LARGE_THRESHOLD))
    expect(s.toasts.value.filter((t) => !t.large)).toHaveLength(1)
    expect(s.toasts.value.filter((t) => t.large)).toHaveLength(1)
  })

  it('关掉弹窗后不会自己弹回来', async () => {
    const store = createToasts()
    const w = mount(ToastHost, {
      props: { store },
      global: { stubs: { teleport: true } },
    })

    store.pushToast('大块内容'.repeat(TOAST_LARGE_THRESHOLD))
    await flushPromises()
    expect(w.find('.toast-body').exists()).toBe(true)

    // 手动关闭
    await w.find('.toast-dialog .el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(w.find('.toast-body').exists()).toBe(false)

    // 后面再弹别的提示, 也不该把旧的弹回来
    store.pushToast('短提示')
    await flushPromises()
    expect(w.find('.toast-body').exists()).toBe(false)
  })

  it('大块内容不会自动消失', () => {
    vi.useFakeTimers()
    const s = createToasts()
    s.pushToast('大块内容'.repeat(TOAST_LARGE_THRESHOLD))
    vi.advanceTimersByTime(TOAST_TIMEOUT_ERROR * 5)
    expect(s.toasts.value).toHaveLength(1)
    vi.useRealTimers()
  })
})

describe('提示条 store', () => {
  it('pushToast 返回 id，dismissToast 能关掉它', () => {
    const s = createToasts()
    const id = s.pushToast('hello')
    expect(s.toasts.value).toHaveLength(1)
    expect(s.toasts.value[0].text).toBe('hello')
    expect(s.toasts.value[0].error).toBe(false)

    s.dismissToast(id)
    expect(s.toasts.value).toHaveLength(0)
  })

  it('不同实例互不干扰', () => {
    const a = createToasts()
    const b = createToasts()
    a.pushToast('a')
    expect(a.toasts.value).toHaveLength(1)
    expect(b.toasts.value).toHaveLength(0)
  })

  it('clearToasts 清空全部', () => {
    const s = createToasts()
    s.pushToast('a')
    s.pushToast('b', true)
    expect(s.toasts.value).toHaveLength(2)
    s.clearToasts()
    expect(s.toasts.value).toHaveLength(0)
  })

  it('自动消失的定时器在 dismiss 后被清掉，不会二次触发', () => {
    vi.useFakeTimers()
    const s = createToasts()
    const id = s.pushToast('x', false, 1000)
    s.dismissToast(id)
    vi.advanceTimersByTime(5000)
    expect(s.toasts.value).toHaveLength(0)
    vi.useRealTimers()
  })
})
