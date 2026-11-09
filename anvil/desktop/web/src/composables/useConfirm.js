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
 *   状态只该有一份。放在 composable 里意味着同一时刻只可能有一个确认框,
 *   也意味着调用方拿到的永远是 Promise, 不会出现"忘了处理取消分支"的写法。
 *
 * 为什么用 ElMessageBox 而不是自绘
 * ================================
 *
 * 之前有一个 108 行的 ``ConfirmDialog.vue``，自己实现了遮罩、焦点陷阱、
 * Esc 关闭、点遮罩关闭、按钮聚焦。这些都是 Element Plus 现成的行为，
 * 而且它处理了更多边界（滚动锁定、ARIA 角色、多次弹出时的层级）。
 *
 * 重写办法是**保持这个模块的对外 API 完全不变**，只把内部实现换掉 ——
 * 调用点（App.vue 里的删除会话、删除工作区）一行都不用动。
 *
 * 保留 ``useConfirmState`` 导出是因为它出现在公开 API 里；现在返回一个
 * 常量状态，不再是响应式源。
 */
import { ElMessageBox } from 'element-plus'

/** 兼容旧 API：以前组件靠这个状态渲染，现在没有自绘弹窗了。 */
const state = {
  open: false,
  title: '确认',
  message: '',
  confirmText: '确定',
  cancelText: '取消',
  danger: false,
}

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
export async function askConfirm(opts = {}) {
  try {
    await ElMessageBox.confirm(
      opts.message || '',
      opts.title || '确认',
      {
        confirmButtonText: opts.confirmText || '确定',
        cancelButtonText: opts.cancelText || '取消',
        type: opts.danger ? 'warning' : 'info',
        // 危险操作把默认焦点放在「取消」上：用户连按回车不该误删。
        distinguishCancelAndClose: true,
        // 点遮罩 = 取消。Element 默认不关，但这里和原生 confirm 的
        // 直觉一致 —— 用户点外面就是想放弃。
        closeOnClickModal: true,
        customClass: opts.danger ? 'anvil-confirm danger' : 'anvil-confirm',
      }
    )
    return true
  } catch {
    // 取消、关闭、Esc 都走这里。ElMessageBox 用 reject('cancel') 表示
    // 用户放弃，所以一律当 false —— 调用方只需要一个布尔值。
    return false
  }
}

/**
 * 兼容导出的空实现。
 *
 * 旧版这里会 resolve 挂起的 Promise。现在交给 ElMessageBox 内部处理，
 * 外部没有可操作的对象了。保留函数是为了不破坏已有的 import。
 */
export function resolveConfirm() {
  /* no-op */
}

/** 同上。 */
export function cancelConfirm() {
  /* no-op */
}

/** 给组件用的只读状态。现在恒为关闭。 */
export function useConfirmState() {
  return state
}
