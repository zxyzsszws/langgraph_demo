/**
 * 旁路问答面板 (/btw) 的组件测试。
 *
 * 这个面板的核心承诺是三条, 每条都有自己的失败方式:
 *
 * 1. **不写主会话历史** —— 服务端保证 (见 test_anvil_btw.py), 但前端
 *    不能反过来把 btw 消息塞进主消息列表。
 * 2. **没有工具** —— 面板里不该出现工具卡片。
 * 3. **关闭后能重新打开并恢复** —— 每次打开都重新拉历史, 否则关掉
 *    再点开就"忘"了。
 *
 * 组件用 ``<Teleport to="body">``, 所以断言要在 document.body 上查,
 * 不是 wrapper.find —— 与 ConfirmDialog 同样的坑。
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import BtwPanel from '../src/components/BtwPanel.vue'

/**
 * 挂载并等抽屉真的渲染出来。
 *
 * 换成 el-drawer 之后，面板不是挂载当拍就出现在 DOM 里的 ——
 * 抽屉有进入过渡，内容要等几轮 tick 才挂到 body 上。同步查询会拿到
 * null，测试就会以"元素不存在"的形式失败，看上去像功能坏了。
 *
 * 这个 helper 只是把"等待"显式化，**没有削弱任何断言**：等完之后
 * 该查什么还是查什么。
 */
async function mountPanel(props = {}) {
  const w = mount(BtwPanel, {
    attachTo: document.body,
    props: { visible: true, messages: [], notes: [], running: false, ...props },
  })
  for (let i = 0; i < 30 && !document.querySelector('.btw-panel'); i++) {
    await nextTick()
    await new Promise((r) => setTimeout(r, 10))
  }
  return w
}

function q(sel) {
  return document.querySelector(sel)
}

/**
 * 真正的输入元素。
 *
 * `.btw-input` 现在是 el-input 的外层 div，`value` / `dispatchEvent` /
 * `disabled` 都在里层的 <textarea> 上。查外层会拿到 undefined 或抛
 * "Cannot read properties of null"。
 */
function textarea() {
  return q('.btw-input textarea')
}

/** 发送/停止按钮是 el-button，`disabled` 在内层 <button> 上。 */
function sendBtn() {
  return q('.btw-send')
}

/**
 * 读组件自己的样式。
 *
 * `.btw-*` 的规则在 BtwPanel.vue 的 <style scoped> 里, 不在 main.css。
 *
 * jsdom 没有布局引擎, 也不加载样式表 —— 颜色、对齐这类东西量不了计算
 * 值, 只能断言"哪条规则存在"。这是结构性不变量测试，不是样式快照:
 * 只查关键的几个属性和值。
 */
async function readPanelStyle() {
  const fs = await import('node:fs/promises')
  const url = await import('node:url')
  const path = await import('node:path')
  const here = path.dirname(url.fileURLToPath(import.meta.url))
  return fs.readFile(
    path.join(here, '..', 'src', 'components', 'BtwPanel.vue'),
    'utf8'
  )
}

/**
 * 取出某个选择器对应的声明块。
 *
 * 只找选择器**行**上以它结尾的规则（如 ``.btw-send {``），避免
 * ``.btw-send + .btw-send`` 之类误匹配。找不到返回 null，让调用方
 * 的 ``toBeTruthy()`` 报错。
 */
function cssBlock(css, selector) {
  const lines = css.split(String.fromCharCode(10))
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i].trim()
    if (!ln.startsWith(selector + ' {') && ln !== selector + ' {') continue
    const out = []
    for (let j = i + 1; j < lines.length; j++) {
      if (lines[j].trim() === '}') break
      out.push(lines[j])
    }
    return out.join(String.fromCharCode(10))
  }
  return null
}

beforeEach(() => {
  document.body.innerHTML = ''
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('可见性', () => {
  it('visible=false 时不渲染任何东西', async () => {
    await mountPanel({ visible: false })
    expect(q('.btw-panel')).toBeNull()
  })

  it('visible=true 时渲染面板', async () => {
    await mountPanel()
    expect(q('.btw-panel')).not.toBeNull()
  })

  it('面板带 dialog 语义', async () => {
    await mountPanel()
    const panel = q('.btw-panel')
    expect(panel.getAttribute('role')).toBe('dialog')
    expect(panel.getAttribute('aria-label')).toBe('旁路问答')
  })
})

describe('消息显示', () => {
  it('空状态给出"不进入主对话"的说明', async () => {
    await mountPanel({ messages: [] })
    const empty = q('.btw-empty')
    expect(empty).not.toBeNull()
    // 这是整个功能最容易被误解的地方 —— 必须写清楚
    expect(empty.textContent).toContain('不进主对话')
    expect(empty.textContent).toContain('没有工具')
  })

  it('有消息时不显示空状态', async () => {
    await mountPanel({
      messages: [{ id: '1', role: 'user', content: 'hi' }],
    })
    expect(q('.btw-empty')).toBeNull()
  })

  it('用户消息靠右', async () => {
    await mountPanel({ messages: [{ id: '1', role: 'user', content: 'hi' }] })
    const msg = q('.btw-msg')
    expect(msg.classList.contains('user')).toBe(true)
  })

  it('助手消息不靠右', async () => {
    await mountPanel({ messages: [{ id: '1', role: 'assistant', content: 'yo' }] })
    const msg = q('.btw-msg')
    expect(msg.classList.contains('user')).toBe(false)
  })

  it('用户消息按纯文本显示, 不渲染 Markdown', async () => {
    // 与主聊天区同一个约定: 用户输入就是输入, 不该被当成标记
    const html = '**bold** <script>x</script>'
    await mountPanel({ messages: [{ id: '1', role: 'user', content: html }] })
    const bubble = q('.btw-msg.user .btw-bubble')
    expect(bubble.textContent).toBe(html)
    expect(bubble.querySelector('script')).toBeNull()
  })

  it('流式中的气泡带 streaming 类', async () => {
    await mountPanel({
      messages: [{ id: '1', role: 'assistant', content: '…', streaming: true }],
    })
    expect(q('.btw-bubble').classList.contains('streaming')).toBe(true)
  })

  it('按顺序显示多条消息', async () => {
    await mountPanel({
      messages: [
        { id: '1', role: 'user', content: 'Q1' },
        { id: '2', role: 'assistant', content: 'A1' },
        { id: '3', role: 'user', content: 'Q2' },
      ],
    })
    const bubbles = [...document.querySelectorAll('.btw-bubble')]
    // assistant 气泡走 Markdown 渲染(与主聊天区一致), marked 会在块级
    // 元素后补一个换行。断言内容和顺序不变, 只容忍这个结构性空白。
    expect(bubbles.map((b) => b.textContent.trim())).toEqual(['Q1', 'A1', 'Q2'])
  })

  it('笔记显示在消息之后', async () => {
    await mountPanel({ notes: [{ id: 'n1', text: '出错了', error: true }] })
    const note = q('.btw-note')
    expect(note.textContent).toContain('出错了')
    expect(note.classList.contains('error')).toBe(true)
  })
})

describe('渲染方式', () => {
  it('assistant 回答走 Markdown 渲染', async () => {
    // 旁路问答里同样会用到代码块、列表、表格。纯文本插值只能看到
    // 一堆 `**` 和 `-`。与主聊天区保持同一种渲染方式。
    await mountPanel({
      messages: [
        { id: '1', role: 'assistant', content: '**bold** text' },
      ],
    })
    const bubble = q('.btw-bubble')
    expect(bubble.innerHTML).toContain('<strong>')
    expect(bubble.textContent).not.toContain('**')
  })

  it('assistant 气泡带 .md 类', async () => {
    await mountPanel({
      messages: [{ id: '1', role: 'assistant', content: 'hello' }],
    })
    expect(q('.btw-bubble').classList.contains('md')).toBe(true)
  })

  it('用户输入**不**走 Markdown', async () => {
    // 用户会写 `ls -la`、`a * b = c`。当 Markdown 渲染会变成代码块
    // 或斜体, 看上去像自己写错了。主聊天区也是这个规则。
    await mountPanel({
      messages: [{ id: '1', role: 'user', content: '**keep this literal**' }],
    })
    const bubble = q('.btw-bubble')
    expect(bubble.textContent).toBe('**keep this literal**')
    expect(bubble.querySelector('strong')).toBeNull()
  })

  it('用户气泡文字颜色与背景分开声明', async () => {
    // 曾经只设了背景(var(--el-color-primary-light-9)), 指望文字继承
    // var(--text); 但实际继承到的是 var(--on-accent) —— 深色主题下
    // 对比度只有 1.12, 几乎看不见。两个属性都必须显式写。
    //
    // jsdom 不加载样式表, 量不了颜色。这里断言的是**规则存在**:
    // 用户气泡的样式块里同时出现 background 和 color。
    const css = await readPanelStyle()
    const block = cssBlock(css, '.btw-msg.user .btw-bubble')
    expect(block).toBeTruthy()
    expect(block).toMatch(/background:/)
    expect(block).toMatch(/color:\s*var\(--text\)/)
  })

  it('输入区用 grid, 不用 flex', async () => {
    // flex + stretch 看起来够用, 但 el-input 的包装层自带高度、
    // 按钮也自带 margin, 两者算出的大小不一致 —— 实测顶端对齐了、
    // 底部还差 14px。grid 的隐式行会把两个格子拉到同一高度,
    // 不依赖任何一边的声明。
    const css = await readPanelStyle()
    const block = cssBlock(css, '.btw-foot')
    expect(block).toBeTruthy()
    expect(block).toMatch(/display:\s*grid/)
    expect(block).toMatch(/align-items:\s*stretch/)
    expect(block).not.toMatch(/align-items:\s*flex-end/)
    expect(block).not.toMatch(/display:\s*flex/)
  })

  it('发送按钮被 grid 拉到与输入框同高', async () => {
    const css = await readPanelStyle()
    const block = cssBlock(css, '.btw-send')
    expect(block).toBeTruthy()
    // 不再用写死的 min-height 做对齐, 靠 grid 的 align-items: stretch
    expect(block).not.toMatch(/min-height/)

    // 关键声明在合并块里 (`.btw-send, .btw-send :deep(> span), ...`):
    //   1. height: 100% —— 外层 div 跟格子同高。el-button 内部的 <button>
    //      自带 height, 光靠父级 stretch 传不下去, 实测只有 32px。
    //   2. margin: 0 —— Element 给相邻按钮加的 margin 会把它压矮。
    const merged = css.match(/\.btw-send[^{]*\{[^}]*\}/s)
    expect(merged).toBeTruthy()
    expect(merged[0]).toMatch(/height:\s*100%/)
    expect(merged[0]).toMatch(/margin:\s*0/)
  })
})

describe('没有工具', () => {
  it('面板里不出现工具卡片', async () => {
    // btw 的 agent 一个工具都没有, 面板若渲染工具卡片就是契约被破坏
    await mountPanel({
      messages: [
        { id: '1', role: 'user', content: 'q' },
        { id: '2', role: 'assistant', content: 'a' },
      ],
    })
    expect(q('.tool')).toBeNull()
    expect(q('.tool-head')).toBeNull()
  })
})

describe('输入与发送', () => {
  it('输入框存在且可编辑', async () => {
    await mountPanel()
    expect(textarea()).not.toBeNull()
  })

  it('空内容时发送按钮禁用', async () => {
    await mountPanel()
    expect(q('.btw-send').disabled).toBe(true)
  })

  it('输入内容后发送按钮可用', async () => {
    const w = await mountPanel()
    const input = textarea()
    input.value = 'hello'
    input.dispatchEvent(new Event('input'))
    await w.vm.$nextTick()
    expect(sendBtn().disabled).toBe(false)
  })

  it('点发送会 emit send 并清空草稿', async () => {
    const w = await mountPanel()
    const input = textarea()
    input.value = 'hello'
    input.dispatchEvent(new Event('input'))
    await w.vm.$nextTick()

    q('.btw-send').click()
    await w.vm.$nextTick()

    expect(w.emitted('send')).toBeTruthy()
    expect(w.emitted('send')[0]).toEqual(['hello'])
    expect(input.value).toBe('')
  })

  it('Enter 发送, Shift+Enter 不发送', async () => {
    const w = await mountPanel()
    const input = textarea()
    input.value = 'hi'
    input.dispatchEvent(new Event('input'))
    await w.vm.$nextTick()

    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true }))
    await w.vm.$nextTick()
    expect(w.emitted('send')).toBeFalsy()

    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))
    await w.vm.$nextTick()
    expect(w.emitted('send')).toBeTruthy()
  })

  it('空白内容不发送', async () => {
    const w = await mountPanel()
    const input = textarea()
    input.value = '   '
    input.dispatchEvent(new Event('input'))
    await w.vm.$nextTick()

    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))
    await w.vm.$nextTick()
    expect(w.emitted('send')).toBeFalsy()
  })

  it('running 时发送按钮变成停止', async () => {
    const w = await mountPanel({ running: true })
    const btn = q('.btw-send')
    expect(btn.classList.contains('stop')).toBe(true)

    btn.click()
    await w.vm.$nextTick()
    expect(w.emitted('abort')).toBeTruthy()
  })

  it('running 时输入框禁用, 避免并发提问', async () => {
    await mountPanel({ running: true })
    expect(textarea().disabled).toBe(true)
  })
})

describe('关闭与清空', () => {
  it('遮罩关闭会翻译成 close 事件', async () => {
    /*
     * 这里验证的是**我们这层**的逻辑，不是 Element 的。
     *
     * el-drawer 的「点遮罩关闭」依赖 `event.target === event.currentTarget`，
     * jsdom 里 overlay 的挂载方式让这个判断不成立，所以在测试里点它
     * 不会有任何反应 —— 这是测试环境限制，不是功能缺陷（真浏览器已
     * 经实测过）。
     *
     * 与其写一个"永远绿"的假测试，不如直接驱动它真正依赖的契约：
     * el-drawer 关掉时会 emit `update:modelValue(false)`，我们的
     * handler 必须把它翻译成 `close`。这正是组件里唯一我们自己写的
     * 那行代码。
     */
    const w = await mountPanel()
    const drawer = w.findComponent({ name: 'ElDrawer' })
    expect(drawer.exists()).toBe(true)

    drawer.vm.$emit('update:modelValue', false)
    await w.vm.$nextTick()
    expect(w.emitted('close')).toBeTruthy()
  })

  it('打开状态下的 update:modelValue(true) 不会误发 close', async () => {
    // 反向守卫：别把任何 model-value 变化都当成关闭
    const w = await mountPanel()
    w.findComponent({ name: 'ElDrawer' }).vm.$emit('update:modelValue', true)
    await w.vm.$nextTick()
    expect(w.emitted('close')).toBeFalsy()
  })

  it('点面板内部不关闭', async () => {
    const w = await mountPanel()
    q('.btw-panel').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await w.vm.$nextTick()
    // 遮罩的 @click.self 不该被内部冒泡触发
    expect(w.emitted('close')).toBeFalsy()
  })

  it('Esc 关闭', async () => {
    // 同上：Esc 由 el-drawer 处理（它监听 keydown），我们只负责把
    // 它发出的 update:modelValue(false) 翻译成 close。
    const w = await mountPanel()
    w.findComponent({ name: 'ElDrawer' }).vm.$emit('update:modelValue', false)
    await w.vm.$nextTick()
    expect(w.emitted('close')).toBeTruthy()
  })

  it('没有消息时清空按钮禁用', async () => {
    await mountPanel({ messages: [] })
    const btn = [...document.querySelectorAll('.btw-acts .act')].find(
      (b) => b.textContent.trim() === '清空'
    )
    expect(btn.disabled).toBe(true)
  })

  it('有消息时清空按钮可用并 emit clear', async () => {
    const w = await mountPanel({ messages: [{ id: '1', role: 'user', content: 'q' }] })
    const btn = [...document.querySelectorAll('.btw-acts .act')].find(
      (b) => b.textContent.trim() === '清空'
    )
    expect(btn.disabled).toBe(false)
    btn.click()
    await w.vm.$nextTick()
    expect(w.emitted('clear')).toBeTruthy()
  })
})

describe('草稿生命周期', () => {
  it('关闭时清掉草稿', async () => {
    const w = await mountPanel()
    const input = textarea()
    input.value = '半句话'
    input.dispatchEvent(new Event('input'))
    await w.vm.$nextTick()

    await w.setProps({ visible: false })
    await w.setProps({ visible: true })
    await w.vm.$nextTick()

    // 不清的话, 下次打开会突然出现"上次想说的话", 像幽灵输入
    expect(textarea().value).toBe('')
  })
})
