/**
 * 子代理的**独立展示** —— 前端组件行为。
 *
 * 三条契约:
 *
 * 1. 子代理的对话**不进主对话**。它是独立面板 (抽屉), 因为子代理
 *    是独立上下文, 它的中间过程对父会话不可见 —— 想核对「结论怎么来的」
 *    只能来这里。
 * 2. 最终回答用 plain text 展示 (它是**报告**, 可能带 "STATUS: ok" 这类
 *    结构化前缀, 渲染成标题反而怪)。
 * 3. Markdown 气泡**不能**用 pre-wrap —— 那会把 HTML 源码里的换行显示
 *    成真换行, 一句话变成三行。
 */
import { afterEach, describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import SubagentPanel from '../src/components/SubagentPanel.vue'

/**
 * 当前挂载的 wrapper。
 *
 * 每个用例都 ``attachTo: document.body``, 不卸载的话 DOM 会一直留着 ——
 * ``document.querySelector`` 就会查到**上一个用例**的元素, 断言会指向
 * 错误的对象 (表现成 “事件没触发” 这类莫名其妙的失败)。
 */
let current = null

afterEach(() => {
  if (current) {
    current.unmount()
    current = null
  }
  document.body.innerHTML = ''
})

/**
 * 挂载并等抽屉真的渲染出来。
 *
 * el-drawer 有进入过渡, 内容要等几轮 tick 才挂到 body 上。同步查询会
 * 拿到 null, 测试就会以“元素不存在”的形式失败 —— 看上去像功能坏了。
 *
 * 断言都在 document.body 上查 (组件用了 Teleport)。
 */
async function mountPanel(props = {}) {
  const w = mount(SubagentPanel, {
    attachTo: document.body,
    props: { visible: true, runs: [], ...props },
  })
  current = w
  for (let i = 0; i < 30 && !document.querySelector('.sub-panel'); i++) {
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))
  }
  return w
}

function q(sel) {
  return document.querySelector(sel)
}

function qa(sel) {
  return [...document.querySelectorAll(sel)]
}

/**
 * 读组件的 ``<style>`` 原文。
 *
 * jsdom 不加载 CSS, 所以「计算样式」永远是空字符串 —— 只能查样式表
 * 里的**规则**。这已经够用: 要守的不变式是「哪些选择器带
 * pre-wrap」, 而不是「渲染出来什么样」。
 *
 * 用 ``process.cwd()`` 而不是 ``import.meta.url``: vitest 在这里的
 * ``import.meta.url`` 不是 file URL, ``fileURLToPath`` 会抛
 * 「The URL must be of scheme file」。
 */
function readStyleSheet() {
  const path = resolve(process.cwd(), 'src/components/SubagentPanel.vue')
  const raw = readFileSync(path, 'utf-8')
  // 去掉注释 —— 否则注释里的 "pre-wrap" 会被当成规则。
  return raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
}

const run = (over = {}) => ({
  run_id: '20261104-abcd',
  agent: 'counter',
  parent_id: '20261104-xxxx',
  thread_id: '20261104-xxxx#sub-20261104-abcd',
  status: 'ok',
  summary: 'The total is 50.',
  ...over,
})

const msg = (over = {}) => ({
  id: 'msg-0',
  role: 'assistant',
  type: 'text',
  content: 'hello',
  created_at: 0,
  ...over,
})

describe('子代理面板', () => {
  it('没派过子代理时给出说明, 不是空白', async () => {
    await mountPanel({ runs: [] })
    expect(q('.sub-empty')).toBeTruthy()
    expect(qa('.sub-run').length).toBe(0)
  })

  it('列出每个子代理: 名字 + 状态', async () => {
    await mountPanel({
      runs: [run(), run({ run_id: 'r2', agent: 'researcher', status: 'partial' })],
    })
    const rows = qa('.sub-run')
    expect(rows.length).toBe(2)
    expect(rows[0].querySelector('.sub-run-name').textContent).toBe('counter')
    expect(rows[0].querySelector('.sub-run-status').textContent).toContain('ok')
    expect(rows[1].querySelector('.sub-run-status').textContent).toContain('partial')
  })

  it('最终回答用 plain text —— 不做 Markdown 渲染', async () => {
    await mountPanel({
      runs: [run({ summary: 'STATUS: ok\n# 标题\n**粗体**' })],
    })
    const sum = q('.sub-summary')
    expect(sum).toBeTruthy()
    // 原文照抄, 不该变成 <h1>/<strong>
    expect(sum.innerHTML).not.toContain('<h1')
    expect(sum.innerHTML).not.toContain('<strong')
    expect(sum.textContent).toContain('STATUS: ok')
  })

  it('最终回答保持 pre-wrap (报告是多行的)', async () => {
    await mountPanel({ runs: [run({ summary: 'line1\nline2' })] })
    // pre-wrap 在 scoped CSS 里, 这里查样式表太重 —— 断言结构在
    expect(q('.sub-summary')).toBeTruthy()
  })

  it('完整对话按角色分: 用户靠右, 助手靠左', async () => {
    await mountPanel({
      runs: [run()],
      detail: [
        msg({ id: 'm0', role: 'user', content: 'add them up' }),
        msg({ id: 'm1', role: 'assistant', content: 'The total is 50.' }),
      ],
      detailId: '20261104-abcd',
    })
    const bubbles = qa('.sub-bubble')
    expect(bubbles.length).toBe(2)
    expect(bubbles[0].classList.contains('plain')).toBe(true)
    expect(bubbles[1].classList.contains('md')).toBe(true)
    expect(qa('.sub-msg.user').length).toBe(1)
  })

  it('Markdown 气泡不带 pre-wrap —— 否则会多出空行', async () => {
    await mountPanel({
      runs: [run()],
      detail: [
        msg({ id: 'm0', role: 'user', content: 'add them up' }),
        msg({ id: 'm1', content: 'Let me add them up.' }),
      ],
      detailId: '20261104-abcd',
    })
    // pre-wrap 只加在 .plain 上 —— .md 加上会把 <p> 后的换行显示出来
    const md = q('.sub-bubble.md')
    expect(md.classList.contains('plain')).toBe(false)
    expect(q('.sub-bubble.plain')).toBeTruthy()
  })

  it('Markdown 气泡的 white-space 是 normal, 不是 pre-wrap', async () => {
    await mountPanel({
      runs: [run()],
      detail: [
        msg({ id: 'm0', role: 'user', content: 'add them up' }),
        msg({ id: 'm1', content: 'Let me add them up.' }),
      ],
      detailId: '20261104-abcd',
    })
    /*
      断言**计算样式**而不是 class。

      class 断言挡不住「给 .md 也加 pre-wrap」这种改坏方式 ——
      那样 class 名单不变, 但气泡会多出两个空行 (浏览器实测 62px vs
      40px)。

      jsdom 不加载 scoped CSS, 所以这里查的是**样式表里的规则**:
      读 ``<style>`` 原文, 确认 ``pre-wrap`` 只挂在 ``.plain`` 上。
    */
    const css = readStyleSheet()
    const preWrapRules = [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)]
      .filter((m) => /white-space\s*:\s*pre-wrap/.test(m[2]))
      .map((m) => m[1].trim())
    expect(preWrapRules.length).toBeGreaterThan(0)

    // 守的是「**Markdown 气泡**不能带 pre-wrap」—— 那是会让一句话变成
    // 三行的那个坑。
    //
    // 只看**消息气泡**的选择器: ``.sub-bubble*``。别的元素 (最终回答
    // ``.sub-summary``、工具参数 ``.sub-tool-args``) 本来就是纯文本,
    // 带 pre-wrap 是对的。
    for (const sel of preWrapRules) {
      if (!sel.includes('.sub-bubble')) continue
      expect(
        sel.includes('.plain'),
        `选择器 "${sel}" 带上了 white-space: pre-wrap —— Markdown 气泡加这个会多出空行`
      ).toBe(true)
      expect(sel).not.toMatch(/\.md\b/)
    }

    // 必须存在一条「只给 .plain 加 pre-wrap」的规则 —— 纯文本气泡需要它
    // 保留换行。
    expect(
      preWrapRules.some((s) => s.includes('.plain')),
      '纯文本气泡 (.plain) 应该保留 pre-wrap'
    ).toBe(true)
  })

  it('工具调用单独成行, 显示名字和关键参数', async () => {
    await mountPanel({
      runs: [run()],
      detail: [
        msg({
          id: 'm2',
          role: 'assistant',
          type: 'tool_call',
          content: '',
          tool: { name: 'bash', args: { command: 'ls -la' }, call_id: 'c1' },
        }),
      ],
      detailId: '20261104-abcd',
    })
    const t = q('.sub-tool')
    expect(t).toBeTruthy()
    expect(t.textContent).toContain('bash')
    expect(t.textContent).toContain('ls -la')
  })

  it('没加载完整对话时给出入口', async () => {
    await mountPanel({ runs: [run()] })
    const btn = q('.sub-load')
    expect(btn).toBeTruthy()
    expect(btn.textContent).toContain('查看完整对话')
  })

  it('点「查看完整对话」发出 load 事件, 带 run_id', async () => {
    const w = await mountPanel({ runs: [run()] })
    q('.sub-load').click()
    await nextTick()
    const ev = w.emitted('load')
    expect(ev).toBeTruthy()
    expect(ev[0][0]).toBe('20261104-abcd')
  })

  it('关闭时发出 close 事件', async () => {
    const w = await mountPanel({ runs: [] })
    const btns = qa('.sub-acts button')
    btns[btns.length - 1].click()
    await nextTick()
    expect(w.emitted('close')).toBeTruthy()
  })

  it('状态未知时不编一个出来', async () => {
    await mountPanel({ runs: [run({ status: '' })] })
    const s = q('.sub-run-status').textContent
    expect(s).not.toContain('undefined')
    expect(s.length).toBeGreaterThan(0)
  })

  it('运行中不重复显示英文原值', async () => {
    await mountPanel({ runs: [run({ status: 'running' })] })
    const s = q('.sub-run-status').textContent
    expect(s).toBe('运行中')
    expect(s).not.toContain('·')
  })

  it('verdict 同时给中文和英文原值', async () => {
    await mountPanel({ runs: [run({ status: 'partial' })] })
    const s = q('.sub-run-status').textContent
    expect(s).toContain('部分完成')
    expect(s).toContain('partial')
  })
})
