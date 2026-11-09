/**
 * 流式气泡的封口规则。
 *
 * 实测的坑: `tool_start` 里原来是
 *     const last = messages[messages.length - 1]
 *     if (last && last.streaming) last.streaming = false
 * —— 只看**最后一条**。一旦中间夹了别的东西(比如漏出来的 tool_result),
 * 前面那个还在 streaming 的正文气泡就漏掉了, 后续 token 继续往它里拼。
 *
 * 结果是"工具结果之后的内容被写进了工具调用之前的正文气泡",
 * 看起来像工具输出混进了 assistant 正文。
 */
import { describe, expect, it, vi } from 'vitest'
import { useChat } from '../src/composables/useChat'

/** 收集 handleEvent 需要的最小 SSE 事件。 */
const ev = (type, data) => ({ type, data })

function setup() {
  const chat = useChat(() => 'T')
  return chat
}

/** 直接驱动 handleEvent —— 它是闭包里导出的唯一入口。 */
function feed(chat, events) {
  for (const e of events) chat._handleEventForTest(e)
}

describe('流式气泡封口', () => {
  it('工具调用前有正文时，正文被封口', () => {
    const c = setup()
    feed(c, [
      ev('token', { delta: 'Let me look.' }),
      ev('tool_start', { call_id: 'c1', name: 'bash', args: {} }),
    ])
    const texts = c.messages.value.filter((m) => m.type === 'text')
    expect(texts.length).toBe(1)
    expect(texts[0].streaming).toBe(false)
  })

  it('工具返回后模型继续输出 → 开新气泡，不写回旧气泡', () => {
    const c = setup()
    feed(c, [
      ev('token', { delta: 'before' }),
      ev('tool_start', { call_id: 'c1', name: 'bash', args: {} }),
      ev('tool_end', { call_id: 'c1', content: 'TOOL_OUTPUT', ok: true }),
      ev('token', { delta: 'after' }),
    ])
    const texts = c.messages.value.filter((m) => m.type === 'text')
    expect(texts.length).toBe(2)
    expect(texts[0].content).toBe('before')
    expect(texts[1].content).toBe('after')
    // 关键断言: 工具输出绝不出现在任何正文气泡里
    for (const t of texts) expect(t.content).not.toContain('TOOL_OUTPUT')
  })

  it('中间夹了未知消息时，旧气泡仍被封口', () => {
    // 这条就是"只看最后一条"的回归: 故意在流式气泡之后插入一条
    // tool_result, 再让 tool_start 到来。
    const c = setup()
    c.messages.value.push({
      id: 'ghost', role: 'assistant', type: 'tool_result',
      result: { call_id: 'old', content: 'X' },
    })
    feed(c, [
      ev('token', { delta: 'text' }),
      ev('tool_start', { call_id: 'c1', name: 'bash', args: {} }),
    ])
    const streaming = c.messages.value.filter((m) => m.streaming)
    expect(streaming.length).toBe(0)
  })

  it('连续两次工具调用各自独立', () => {
    const c = setup()
    feed(c, [
      ev('token', { delta: 'a' }),
      ev('tool_start', { call_id: 'c1', name: 'read', args: {} }),
      ev('tool_end', { call_id: 'c1', content: 'R1', ok: true }),
      ev('tool_start', { call_id: 'c2', name: 'bash', args: {} }),
      ev('tool_end', { call_id: 'c2', content: 'R2', ok: true }),
      ev('token', { delta: 'z' }),
    ])
    const cards = c.messages.value.filter((m) => m.type === 'tool_call')
    expect(cards.length).toBe(2)
    expect(cards[0].toolResult.content).toBe('R1')
    expect(cards[1].toolResult.content).toBe('R2')
    const texts = c.messages.value.filter((m) => m.type === 'text')
    expect(texts.map((t) => t.content).join('')).toBe('az')
  })
})

describe('tool_result 不得进入 MessageItem', () => {
  /**
   * App.vue 原来是 `<MessageItem v-else>` —— 任何不认识的类型都当普通消息
   * 渲染。tool_result 一旦因为 call_id 对不上而没被合并掉, 就会渲染成
   * 一大坨工具输出正文。
   *
   * 这里测的是 replaceMessages 的兜底: 孤儿 tool_result 必须被丢弃,
   * 而不是变成一条正文。
   */
  it('call_id 匹配不上时被丢弃，不变成正文', () => {
    const c = setup()
    c.replaceMessages([
      { id: 'a', role: 'assistant', type: 'text', content: 'hello' },
      { id: 'b', role: 'assistant', type: 'tool_result', result: { call_id: 'nope', content: 'ORPHAN' } },
    ])
    const bodies = c.messages.value.filter((m) => m.type === 'text')
    expect(bodies.map((b) => b.content)).toEqual(['hello'])
    for (const m of c.messages.value) {
      expect(m.type).not.toBe('tool_result')
    }
  })

  it('正常配对时被合并进卡片', () => {
    const c = setup()
    c.replaceMessages([
      { id: 'a', role: 'assistant', type: 'tool_call', tool: { name: 'bash', args: {}, call_id: 'c1' } },
      { id: 'b', role: 'assistant', type: 'tool_result', result: { call_id: 'c1', content: 'OUT', ok: true } },
    ])
    expect(c.messages.value.length).toBe(1)
    expect(c.messages.value[0].toolResult.content).toBe('OUT')
  })
})

describe('thinking 事件', () => {
  /**
   * 思考过程挂在**同一条**气泡上, 不进 content。
   *
   * 为什么单独测: 之前这个路径完全没有测试覆盖, 而它恰好是
   * 「回答过程中思考过程不完整 / 不显示」的直接来源 ——
   * 服务端算差量算错了, 前端只是忠实地把错的显示出来。
   */
  it('thinking 累积到 reasoning, 不进 content', () => {
    const c = setup()
    feed(c, [
      ev('thinking', { delta: 'part A ' }),
      ev('thinking', { delta: 'part B' }),
    ])
    const texts = c.messages.value.filter((m) => m.type === 'text')
    expect(texts.length).toBe(1)
    expect(texts[0].reasoning).toBe('part A part B')
    expect(texts[0].content).toBe('')
  })

  it('thinking 不影响正文气泡的内容', () => {
    const c = setup()
    feed(c, [
      ev('thinking', { delta: 'thinking...' }),
      ev('token', { delta: 'answer' }),
    ])
    const texts = c.messages.value.filter((m) => m.type === 'text')
    expect(texts.length).toBe(1)
    expect(texts[0].content).toBe('answer')
    expect(texts[0].reasoning).toBe('thinking...')
  })

  it('工具调用后 thinking 挂到新的气泡上', () => {
    // 工具卡片会把上一条正文气泡封口。之后模型继续思考 ——
    // 那段思考属于**新**的气泡, 不能塞回已经封口的那条。
    const c = setup()
    feed(c, [
      ev('thinking', { delta: 'before tool' }),
      ev('tool_start', { call_id: 'c1', name: 'bash', args: {} }),
      ev('thinking', { delta: 'after tool' }),
    ])
    const texts = c.messages.value.filter((m) => m.type === 'text')
    expect(texts.length).toBe(2)
    expect(texts[0].reasoning).toBe('before tool')
    expect(texts[1].reasoning).toBe('after tool')
  })

  it('空 delta 不新建气泡', () => {
    const c = setup()
    feed(c, [ev('thinking', { delta: '' })])
    expect(c.messages.value.length).toBe(0)
  })
})
