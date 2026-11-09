/**
 * 工具卡片展开 / 结果展示。
 *
 * 实测的坑: 模板只绑了 `state`, 而 state 里的 `open` 意思是"被拒时自动
 * 展开"; 用户点击写的是另一个局部 ref `open`。两个含义共用一个类名,
 * 于是 CSS 的 `.tool-body { display: none }` 永远压住 `v-show`, 用户在
 * 正常卡片上点击**展不开** —— 看起来像结果丢了。
 *
 * 修法: 用户展开用独立的 `.expanded` 类。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolCard from '../src/components/ToolCard.vue'

const card = (name, content, ok = true) => ({
  role: 'assistant',
  type: 'tool_call',
  content: '',
  tool: { name, args: { path: 'a.py' }, call_id: 'c1' },
  toolResult: { call_id: 'c1', ok, content, duration_ms: 5 },
})

describe('ToolCard 展开', () => {
  it('点击后带上 expanded 类', async () => {
    const w = mount(ToolCard, { props: { message: card('bash', 'hi') } })
    expect(w.find('.tool').classes()).not.toContain('expanded')
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tool').classes()).toContain('expanded')
  })

  it('再点一次收起', async () => {
    const w = mount(ToolCard, { props: { message: card('bash', 'hi') } })
    await w.find('.tool-head').trigger('click')
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tool').classes()).not.toContain('expanded')
  })

  it('被拒的卡片保留 rejected 标记（CSS 让它默认展开）', () => {
    const msg = card('bash', 'Blocked by security policy: x', false)
    msg.toolResult.rejected = true
    const w = mount(ToolCard, { props: { message: msg } })
    expect(w.find('.tool').classes()).toContain('rejected')
  })
})

describe('工具结果展示', () => {
  it('read 的行号列被拆成独立一栏', async () => {
    const content = '     1\timport os\n     2\tprint(1)'
    const w = mount(ToolCard, { props: { message: card('read', content) } })
    await w.find('.tool-head').trigger('click')
    expect(w.findAll('.tcl-row').length).toBe(2)
    expect(w.findAll('.tcl-no')[0].text()).toBe('1')
    expect(w.findAll('.tcl-src')[0].text()).toBe('import os')
  })

  it('行号栏不参与文本复制（user-select: none 在 CSS）', async () => {
    const w = mount(ToolCard, { props: { message: card('read', '     1\tx') } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-no').exists()).toBe(true)
  })

  it('单行 JSON 被美化', async () => {
    const w = mount(ToolCard, { props: { message: card('bash', '{"a":1,"b":[2]}') } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-json').text()).toContain('\n')
    expect(w.find('.tcl-json').text()).toContain('"a": 1')
  })

  it('多行 JSON 保持原样 —— 生产方已经排好版了', async () => {
    const src = '{\n  "a": 1\n}'
    const w = mount(ToolCard, { props: { message: card('bash', src) } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-json').exists()).toBe(false)
    expect(w.find('.tool-body').text()).toContain('"a": 1')
  })

  it('坏 JSON 不报错，原样显示', async () => {
    const w = mount(ToolCard, { props: { message: card('bash', '{"a":') } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tool-body').text()).toContain('{"a":')
  })

  it('超长数组不做美化 —— 6000 字会展开成 3000 行', async () => {
    // 限制按**输出行数**而不是输入字符数: 紧凑数组很短但展开很长
    const big = '[' + Array(3000).fill('1').join(',') + ']'
    const w = mount(ToolCard, { props: { message: card('bash', big) } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-json').exists()).toBe(false)
  })

  it('容量内的 JSON 仍然美化', async () => {
    const w = mount(ToolCard, { props: { message: card('bash', '{"a":1,"b":2}') } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('.tcl-json').exists()).toBe(true)
  })

  it('工具结果**不**渲染 Markdown', async () => {
    // `|` 表格、`#` 标题在工具结果里是字面量, 不是语法
    const src = '# not a heading\n| a | b |\n|---|---|\n**not bold**'
    const w = mount(ToolCard, { props: { message: card('bash', src) } })
    await w.find('.tool-head').trigger('click')
    expect(w.find('h1').exists()).toBe(false)
    expect(w.find('table').exists()).toBe(false)
    expect(w.find('strong').exists()).toBe(false)
    expect(w.find('.tool-body').text()).toContain('**not bold**')
  })
})
