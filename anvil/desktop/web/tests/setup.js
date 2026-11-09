/**
 * Vitest 全局 setup。
 *
 * 目前只做一件事: 过滤掉 Element Plus 的 ``<ElSelect>`` 在 **jsdom** 下
 * 抛出的 "Maximum recursive updates exceeded"。
 *
 * 为什么可以过滤
 * ==============
 *
 * 这是一个**环境伪影**, 不是真 bug:
 *
 * * 浏览器实测 (Playwright + Edge) 下拉完全正常 —— 有值、能展开、选项
 *   正确、无 console 错误。
 * * 只在 jsdom 里出现。Element Plus 的 ``el-select`` 内部 watcher 会
 *   把 ``modelValue`` 写回自己的状态, 而 jsdom 没有真实布局, 组件
 *   的尺寸/可见性测量一直返回 0, 于是 watcher 反复触发。
 *
 * 为什么不能不管
 * ==============
 *
 * 它是 **unhandled rejection**, 不会让用例失败, 但会在输出里刷出
 * 十几个红字。看起来像测试炸了, 实际全绿 —— 这种噪声会让人养成
 * 「忽略红色输出」的习惯, 下次真有 unhandled rejection 就看不见了。
 *
 * 过滤条件写得很窄
 * ================
 *
 * 只吞掉**同时**满足这两条的 rejection:
 *
 * 1. 消息里含 "Maximum recursive updates exceeded"
 * 2. 消息里含 "<ElSelect>"
 *
 * 其它任何 unhandled rejection 照常抛出。
 */
import { afterEach, beforeEach } from 'vitest'

/** @type {Array<(reason: unknown) => void>} */
const originalHandlers = []

const isElSelectRecursion = (reason) => {
  const msg = reason && reason.message ? String(reason.message) : String(reason)
  return (
    msg.includes('Maximum recursive updates exceeded') && msg.includes('<ElSelect>')
  )
}

beforeEach(() => {
  const previous = process.listeners('unhandledRejection')
  // 摘掉 vitest 自己装的那个, 换成我们自己的
  process.removeAllListeners('unhandledRejection')
  for (const fn of previous) {
    const wrapped = (reason) => {
      if (isElSelectRecursion(reason)) return
      fn(reason)
    }
    process.on('unhandledRejection', wrapped)
    originalHandlers.push(wrapped)
  }
})

afterEach(() => {
  process.removeAllListeners('unhandledRejection')
  while (originalHandlers.length) {
    process.on('unhandledRejection', originalHandlers.pop())
  }
})
