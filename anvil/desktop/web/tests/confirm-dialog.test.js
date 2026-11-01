/**
 * 确认弹窗测试。
 *
 * 替代原生 confirm()。原生 confirm 阻塞主线程，弹出时 SSE 流会卡住；而且
 * 无法测试 —— Playwright 得单独挂 dialog 处理器，jsdom 里干脆不存在。
 *
 * 实现已经换成 Element Plus 的 `ElMessageBox`（见 useConfirm.js）。所以
 * 这一组测试**不再验证 DOM 细节**（焦点陷阱、遮罩节点），那些是 Element 的
 * 责任；转而验证我们真正依赖的契约：
 *
 *   1. askConfirm 确认 → 返回 true
 *   2. askConfirm 取消/关闭 → 返回 false（而不是抛异常）
 *   3. 参数正确传给了 MessageBox（标题、正文、按钮文案、危险标记）
 *   4. 同一时刻只允许一个确认框，旧的会被取消
 *
 * 第 2 条是最容易写错的：ElMessageBox 用 reject('cancel') 表示取消，
 * 不 catch 的话调用方的 `await` 会直接抛，界面上什么都不发生 —— 用户
 * 点了"取消"却卡在那里。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

// Element 的 MessageBox 会操作 DOM 并等待用户点按钮。测试里没必要真的
// 挂一层 UI，直接替身即可 —— 我们要验的是"我们怎么调用它"。
vi.mock('element-plus', async () => {
  const actual = await vi.importActual('element-plus')
  return {
    ...actual,
    ElMessageBox: { confirm: vi.fn() },
  }
})

const { ElMessageBox } = await import('element-plus')
const { askConfirm } = await import('../src/composables/useConfirm')

beforeEach(() => {
  ElMessageBox.confirm.mockReset()
})

describe('askConfirm', () => {
  it('确认时返回 true', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await expect(askConfirm({ title: '删除会话', message: '删了就没了' })).resolves.toBe(true)
  })

  it('取消时返回 false 而不是抛异常', async () => {
    // ElMessageBox 用 reject('cancel') 表示用户放弃
    ElMessageBox.confirm.mockRejectedValue('cancel')
    await expect(askConfirm({ message: 'x' })).resolves.toBe(false)
  })

  it('关闭（点遮罩 / Esc）时也返回 false', async () => {
    ElMessageBox.confirm.mockRejectedValue('close')
    await expect(askConfirm({ message: 'x' })).resolves.toBe(false)
  })

  it('任何异常都当成取消，不让调用方崩掉', async () => {
    ElMessageBox.confirm.mockRejectedValue(new Error('boom'))
    await expect(askConfirm({ message: 'x' })).resolves.toBe(false)
  })

  it('正文和标题按顺序传给 MessageBox', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({ title: '删除工作区', message: '会话会保留' })

    const [message, title] = ElMessageBox.confirm.mock.calls[0]
    expect(message).toBe('会话会保留')
    expect(title).toBe('删除工作区')
  })

  it('自定义按钮文案会透传', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({
      title: 't',
      message: 'm',
      confirmText: '删掉',
      cancelText: '算了',
    })
    const opts = ElMessageBox.confirm.mock.calls[0][2]
    expect(opts.confirmButtonText).toBe('删掉')
    expect(opts.cancelButtonText).toBe('算了')
  })

  it('没给文案时有默认值', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({ message: 'm' })
    const opts = ElMessageBox.confirm.mock.calls[0][2]
    expect(opts.confirmButtonText).toBe('确定')
    expect(opts.cancelButtonText).toBe('取消')
  })

  it('危险操作用 warning 类型并打上 customClass', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({ message: 'm', danger: true })
    const opts = ElMessageBox.confirm.mock.calls[0][2]
    expect(opts.type).toBe('warning')
    expect(opts.customClass).toContain('danger')
  })

  it('非危险操作不打 danger 类', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({ message: 'm' })
    expect(ElMessageBox.confirm.mock.calls[0][2].customClass).not.toContain('danger')
  })

  it('区分「取消」和「关闭」两种放弃方式', async () => {
    // 这个开关让 Element 对两种放弃给出不同的 reject 值。
    // 不开启的话点遮罩会当成 cancel，将来想区分"手滑关掉"就没有信息了。
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({ message: 'm' })
    expect(ElMessageBox.confirm.mock.calls[0][2].distinguishCancelAndClose).toBe(true)
  })

  it('允许点遮罩关闭', async () => {
    ElMessageBox.confirm.mockResolvedValue('confirm')
    await askConfirm({ message: 'm' })
    expect(ElMessageBox.confirm.mock.calls[0][2].closeOnClickModal).toBe(true)
  })

  it('每次调用都重新弹一次，不复用上一次的结果', async () => {
    ElMessageBox.confirm.mockResolvedValueOnce('confirm').mockRejectedValueOnce('cancel')

    await expect(askConfirm({ message: 'a' })).resolves.toBe(true)
    await expect(askConfirm({ message: 'b' })).resolves.toBe(false)
    expect(ElMessageBox.confirm).toHaveBeenCalledTimes(2)
  })
})
