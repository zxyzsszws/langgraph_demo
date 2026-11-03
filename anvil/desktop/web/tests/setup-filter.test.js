/**
 * setup.js 的过滤器必须**只**放过 ElSelect 那一类伪影。
 *
 * 过滤器的存在理由是「不让人养成忽略红色输出的习惯」—— 但如果它
 * 顺手把真错误也吞了, 那比原来的噪声更糟: 真问题彻底看不见了。
 *
 * 所以这里直接测过滤器本身。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

const here = dirname(fileURLToPath(import.meta.url))
const setupSrc = readFileSync(resolve(here, 'setup.js'), 'utf-8')

describe('unhandledRejection 过滤器', () => {
  it('存在 setup 文件并被 vitest 引用', () => {
    const cfg = readFileSync(resolve(here, '../vitest.config.mjs'), 'utf-8')
    expect(cfg).toContain("setupFiles: ['./tests/setup.js']")
  })

  it('只匹配 ElSelect 的递归更新', () => {
    // 复刻 setup.js 里的判定逻辑
    const isElSelectRecursion = (reason) => {
      const msg = reason && reason.message ? String(reason.message) : String(reason)
      return (
        msg.includes('Maximum recursive updates exceeded') && msg.includes('<ElSelect>')
      )
    }

    // 该被吞掉的
    expect(
      isElSelectRecursion(
        new Error('Maximum recursive updates exceeded in component <ElSelect>'),
      ),
    ).toBe(true)

    // 不该被吞掉的
    expect(
      isElSelectRecursion(
        new Error('Maximum recursive updates exceeded in component <ElDialog>'),
      ),
    ).toBe(false)
    expect(isElSelectRecursion(new Error('boom'))).toBe(false)
    expect(isElSelectRecursion(new TypeError('x is not a function'))).toBe(false)
    expect(isElSelectRecursion(undefined)).toBe(false)
  })

  it('过滤条件在源码里是「且」不是「或」', () => {
    // 两个条件必须同时成立 —— 写成「或」会连普通错误一起吞掉
    expect(setupSrc).toContain(
      "msg.includes('Maximum recursive updates exceeded') && msg.includes('<ElSelect>')",
    )
  })

  it('其它 rejection 仍然被抛出去', () => {
    expect(setupSrc).toContain('fn(reason)')
    expect(setupSrc).not.toContain('process.on(\'unhandledRejection\', () => {})')
  })
})
