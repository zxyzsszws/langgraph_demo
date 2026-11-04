/**
 * `subagent` 工具卡片的展示。
 *
 * 子代理的参数比别的工具多 (agent / task / context / model)。
 * 卡片上只该显示**两件**有用的东西: 派给谁、干什么。
 * `context` 和 `model` 是补充, 展开后能看到。
 *
 * 为什么要单独测: 参数渲染的分支很容易写漏, 而漏了的后果是
 * 卡片上显示一串 `agent="counter" task="..."` 的 JSON —— 用户看不懂,
 * 模型的重试率也会上升。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolCard from '../src/components/ToolCard.vue'

const subCard = (args, content = 'STATUS: ok') => ({
  role: 'assistant',
  type: 'tool_call',
  content: '',
  tool: { name: 'subagent', args, call_id: 'c1' },
  toolResult: { call_id: 'c1', ok: true, content, duration_ms: 12 },
})

describe('subagent 工具卡片', () => {
  it('显示派给谁和干什么', () => {
    const w = mount(ToolCard, {
      props: {
        message: subCard({ agent: 'counter', task: 'Add up 1, 2, 3' }),
      },
    })
    const text = w.find('.tool-head').text()
    expect(text).toContain('counter')
    expect(text).toContain('Add up 1, 2, 3')
  })

  it('不显示原始 JSON', () => {
    const w = mount(ToolCard, {
      props: {
        message: subCard({ agent: 'counter', task: 'Add up 1, 2, 3' }),
      },
    })
    const text = w.find('.tool-head').text()
    expect(text).not.toContain('agent=')
    expect(text).not.toContain('{"agent"')
  })

  it('没给 task 时只显示子代理名', () => {
    const w = mount(ToolCard, {
      props: { message: subCard({ agent: 'counter' }) },
    })
    const text = w.find('.tool-head').text()
    expect(text).toContain('counter')
  })

  it('没给 agent 时有兜底文案', () => {
    const w = mount(ToolCard, {
      props: { message: subCard({ task: 'Do something' }) },
    })
    const text = w.find('.tool-head').text()
    expect(text).toContain('未指定')
  })

  it('context 与 model 展开后仍可见', async () => {
    const w = mount(ToolCard, {
      props: {
        message: subCard({
          agent: 'counter',
          task: 'Add up',
          context: 'we already know X',
          model: 'some-model',
        }),
      },
    })
    await w.find('.tool-head').trigger('click')
    const body = w.find('.tool-body').text()
    expect(body).toContain('we already know X')
    expect(body).toContain('some-model')
  })

  it('工具结果永远是纯文本, 不做 Markdown 渲染', async () => {
    const w = mount(ToolCard, {
      props: {
        message: subCard(
          { agent: 'counter', task: 'x' },
          'STATUS: ok\n\n**not bold**'
        ),
      },
    })
    await w.find('.tool-head').trigger('click')
    const body = w.find('.tool-body')
    expect(body.find('strong').exists()).toBe(false)
    expect(body.text()).toContain('**not bold**')
  })

  it('展开后有「查看子代理对话」入口', async () => {
    const w = mount(ToolCard, {
      props: { message: subCard({ agent: 'counter', task: 'x' }) },
    })
    await w.find('.tool-head').trigger('click')
    const btn = w.find('.tcl-sub-open')
    expect(btn.exists()).toBe(true)
    expect(btn.text()).toContain('查看子代理对话')
  })

  it('点入口发出 open-subagent 事件', async () => {
    const w = mount(ToolCard, {
      props: { message: subCard({ agent: 'counter', task: 'x' }) },
    })
    await w.find('.tool-head').trigger('click')
    await w.find('.tcl-sub-open').trigger('click')
    expect(w.emitted('open-subagent')).toBeTruthy()
  })

  it('被护栏拦下的子代理不给入口 —— 没跑完, 没东西可看', async () => {
    const w = mount(ToolCard, {
      props: {
        message: {
          role: 'assistant',
          type: 'tool_call',
          content: '',
          tool: { name: 'subagent', args: { agent: 'counter' }, call_id: 'c1' },
          toolResult: { call_id: 'c1', ok: false, rejected: true, content: 'denied' },
        },
      },
    })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-sub-open').exists()).toBe(false)
  })

  it('不是子代理的工具不给入口', async () => {
    const w = mount(ToolCard, {
      props: {
        message: {
          role: 'assistant',
          type: 'tool_call',
          content: '',
          tool: { name: 'read', args: { path: 'a.txt' }, call_id: 'c1' },
          toolResult: { call_id: 'c1', ok: true, content: 'hello' },
        },
      },
    })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-sub-open').exists()).toBe(false)
  })
})
