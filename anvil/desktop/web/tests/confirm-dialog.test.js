/**
 * 确认弹窗测试。
 *
 * 替代原生 confirm()。原生 confirm 阻塞主线程，弹出时 SSE 流会卡住；而且
 * 无法测试 —— Playwright 得单独挂 dialog 处理器，jsdom 里干脆不存在。
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ConfirmDialog from '../src/components/ConfirmDialog.vue'
import {
  askConfirm,
  cancelConfirm,
  resolveConfirm,
  useConfirmState,
} from '../src/composables/useConfirm'

/**
 * 挂载弹窗。
 *
 * 组件用 ``<Teleport to="body">`` 把内容传出去 —— 这样弹窗不会被父级的
 * ``overflow: hidden`` 或 ``transform`` 裁掉。代价是在 jsdom 里内容**不在**
 * wrapper 内部，必须去 document.body 上查。
 *
 * 用 ``document.querySelector`` 而不是 ``wrapper.find`` 就是这个原因。
 */
function mountDialog(props = {}) {
  return mount(ConfirmDialog, {
    props: { open: true, message: '确定要删除吗？', ...props },
    attachTo: document.body,
  })
}

/** 在 teleport 目标里查元素。 */
const $ = (sel) => document.querySelector(sel)
const $$ = (sel) => [...document.querySelectorAll(sel)]

/**
 * 等到"打开后"的副作用跑完。
 *
 * 组件在 watch(open) 里 ``await nextTick()`` 之后才聚焦和挂 keydown 监听。
 * 只 await 一次 nextTick 不够 —— 那个 await 在 watcher 内部，外面还要
 * 再让一轮微任务过去。
 */
async function flushed() {
  await Promise.resolve()
  await new Promise((r) => setTimeout(r, 0))
  await new Promise((r) => setTimeout(r, 0))
}

beforeEach(() => {
  // 每个用例清掉上一个用例留下的 DOM (teleport 到 body, 不会自动回收)
  document.body.innerHTML = ''
})

describe('ConfirmDialog', () => {
  it('renders nothing when closed', () => {
    mountDialog({ open: false })
    expect($('.modal')).toBeNull()
  })

  it('renders title, message and both buttons', () => {
    mountDialog({ title: '删除会话', message: '消息会一并清除' })
    expect($('.modal-title').textContent).toBe('删除会话')
    expect($('.modal-body').textContent).toBe('消息会一并清除')
    const btns = $$('.modal-btn')
    expect(btns).toHaveLength(2)
    expect(btns[0].textContent.trim()).toBe('取消')
    expect(btns[1].textContent.trim()).toBe('确定')
  })

  it('emits confirm when the primary button is clicked', async () => {
    const w = mountDialog()
    $$('.modal-btn')[1].click()
    await w.vm.$nextTick()
    expect(w.emitted('confirm')).toHaveLength(1)
  })

  it('emits cancel when the secondary button is clicked', async () => {
    const w = mountDialog()
    $$('.modal-btn')[0].click()
    await w.vm.$nextTick()
    expect(w.emitted('cancel')).toHaveLength(1)
  })

  it('cancels when the mask is clicked', async () => {
    // 点遮罩 = 放弃，不能等于确认
    const w = mountDialog()
    $('.modal-mask').click()
    await w.vm.$nextTick()
    expect(w.emitted('cancel')).toHaveLength(1)
    expect(w.emitted('confirm')).toBeUndefined()
  })

  it('does NOT cancel when clicking inside the dialog', async () => {
    // 在弹窗内部点（比如选中文字）不该关掉它
    const w = mountDialog()
    $('.modal').click()
    await w.vm.$nextTick()
    expect(w.emitted('cancel')).toBeUndefined()
  })

  it('dismisses on Escape', async () => {
    const w = mountDialog()
    await flushed()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await w.vm.$nextTick()
    expect(w.emitted('cancel')).toHaveLength(1)
  })

  it('confirms on Enter', async () => {
    const w = mountDialog()
    await flushed()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))
    await w.vm.$nextTick()
    expect(w.emitted('confirm')).toHaveLength(1)
  })

  it('marks the primary button danger for destructive actions', () => {
    mountDialog({ danger: true })
    expect($$('.modal-btn')[1].classList.contains('danger')).toBe(true)
  })

  it('does not mark a normal action as dangerous', () => {
    mountDialog({ danger: false })
    expect($$('.modal-btn')[1].classList.contains('danger')).toBe(false)
  })

  it('focuses the cancel button, not the confirm button', async () => {
    // 默认焦点给"取消": 用户敲回车时应该是"没打算删", 不是"手滑删了"
    mountDialog()
    await flushed()
    expect(document.activeElement).toBe($$('.modal-btn')[0])
  })

  it('uses custom button labels', () => {
    mountDialog({ confirmText: '删除', cancelText: '算了' })
    const btns = $$('.modal-btn')
    expect(btns[0].textContent.trim()).toBe('算了')
    expect(btns[1].textContent.trim()).toBe('删除')
  })

  it('has accessible role and aria wiring', () => {
    mountDialog({ title: '删除' })
    const modal = $('.modal')
    expect(modal.getAttribute('role')).toBe('alertdialog')
    expect(modal.getAttribute('aria-modal')).toBe('true')
    expect(modal.getAttribute('aria-labelledby')).toBe($('.modal-title').id)
    expect(modal.getAttribute('aria-describedby')).toBe($('.modal-body').id)
  })
})

describe('askConfirm', () => {
  beforeEach(() => {
    // 每个用例前清掉可能残留的状态
    cancelConfirm()
  })

  it('resolves true when confirmed', async () => {
    const p = askConfirm({ message: 'x' })
    resolveConfirm()
    await expect(p).resolves.toBe(true)
  })

  it('resolves false when cancelled', async () => {
    const p = askConfirm({ message: 'x' })
    cancelConfirm()
    await expect(p).resolves.toBe(false)
  })

  it('shares one state object across callers', () => {
    // 只该有一个确认框; 每个调用点各持一份状态会出现叠在一起的弹窗
    const a = useConfirmState()
    const b = useConfirmState()
    expect(a).toBe(b)
  })

  it('populates the state from the options', () => {
    askConfirm({ title: '删除会话', message: '不能恢复', confirmText: '删除', danger: true })
    const s = useConfirmState()
    expect(s.title).toBe('删除会话')
    expect(s.message).toBe('不能恢复')
    expect(s.confirmText).toBe('删除')
    expect(s.danger).toBe(true)
    expect(s.open).toBe(true)
    cancelConfirm()
  })

  it('defaults to 确定 / 取消', () => {
    askConfirm({ message: 'x' })
    const s = useConfirmState()
    expect(s.confirmText).toBe('确定')
    expect(s.cancelText).toBe('取消')
    expect(s.danger).toBe(false)
    cancelConfirm()
  })

  it('closes the dialog after resolving', () => {
    askConfirm({ message: 'x' })
    resolveConfirm()
    expect(useConfirmState().open).toBe(false)
  })

  it('resolves the previous promise as false when a new one opens', async () => {
    // 否则旧的 await 永远不返回 —— 调用方挂在那里, 后续代码不执行
    const first = askConfirm({ message: 'a' })
    const second = askConfirm({ message: 'b' })
    await expect(first).resolves.toBe(false)
    resolveConfirm()
    await expect(second).resolves.toBe(true)
  })
})
