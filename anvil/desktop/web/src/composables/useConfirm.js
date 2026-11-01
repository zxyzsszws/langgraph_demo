/**
 * 命令式二次确认。
 *
 * 原生 ``confirm()`` 是同步的, 表达式直接得到布尔值::
 *
 *     if (!confirm('删除?')) return
 *
 * 自定义弹窗必须是异步的 —— 它要等用户点按钮。所以调用点改成::
 *
 *     if (!(await askConfirm({ title: '删除会话', message: '...' }))) return
 *
 * 为什么不把弹窗塞进每个组件:
 *   状态 (open / title / message / resolve) 只该有一份。放在 composable 里
 *   意味着同一时刻只可能有一个确认框, 也意味着调用方拿到的永远是 Promise,
 *   不会出现"忘了处理取消分支"的写法。
 */
import { reactive } from 'vue'

const state = reactive({
  open: false,
  title: '确认',
  message: '',
  confirmText: '确定',
  cancelText: '取消',
  danger: false,
})

/** 当前挂在弹窗上的 resolve。同一时刻只允许一个确认框。 */
let pending = null

/**
 * 弹出确认框, 等用户选择。
 *
 * @param {object} opts
 * @param {string} opts.title       标题, 动词短语 («删除会话»)
 * @param {string} opts.message     正文, 说清后果
 * @param {string} [opts.confirmText] 确认按钮文案, 默认「确定」
 * @param {string} [opts.cancelText]  取消按钮文案, 默认「取消」
 * @param {boolean} [opts.danger]   危险操作用红色确认按钮
 * @returns {Promise<boolean>} 确认返回 true, 取消返回 false
 */
export function askConfirm(opts = {}) {
  // 上一个还没作答就来了新的: 当作取消, 否则旧 Promise 永远悬着,
  // 调用方的 await 再也不会返回
  if (pending) {
    pending(false)
    pending = null
  }

  state.title = opts.title || '确认'
  state.message = opts.message || ''
  state.confirmText = opts.confirmText || '确定'
  state.cancelText = opts.cancelText || '取消'
  state.danger = Boolean(opts.danger)
  state.open = true

  return new Promise((resolve) => {
    pending = resolve
  })
}

/** 用户点了确认。 */
export function resolveConfirm() {
  state.open = false
  const r = pending
  pending = null
  if (r) r(true)
}

/** 用户点了取消 (或按 Esc / 点遮罩)。 */
export function cancelConfirm() {
  state.open = false
  const r = pending
  pending = null
  if (r) r(false)
}

/** 给组件用的只读状态。 */
export function useConfirmState() {
  return state
}
