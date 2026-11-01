/**
 * 思考过程在前端的显示。
 *
 * 三条契约:
 *
 * 1. **默认折叠** —— thinking 常常比答案长好几倍, 展开会把正文挤出屏幕
 * 2. **挂在同一条气泡上** —— 不是独立消息; 它和答案是同一轮的产物
 * 3. **不进 content** —— 否则"复制这条消息"会把思考也复制走
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import MessageItem from '../src/components/MessageItem.vue'

function mountMsg(extra = {}) {
  return mount(MessageItem, {
    props: {
      message: { id: 'm1', role: 'assistant', content: '391', ...extra },
    },
  })
}

describe('思考过程', () => {
  it('有 reasoning 时渲染折叠块', () => {
    const w = mountMsg({ reasoning: '17*23 = 391' })
    expect(w.find('.think').exists()).toBe(true)
  })

  it('没有 reasoning 时不渲染', () => {
    expect(mountMsg().find('.think').exists()).toBe(false)
  })

  it('用户消息不渲染 thinking', () => {
    const w = mountMsg({ role: 'user', content: 'hi', reasoning: '不应该出现' })
    expect(w.find('.think').exists()).toBe(false)
  })

  it('默认是折叠的', () => {
    const w = mountMsg({ reasoning: 'x' })
    // <details> 没有 open 属性 = 折叠
    expect(w.find('.think').attributes('open')).toBeUndefined()
  })

  it('用原生 <details> —— 键盘可达性和搜索展开是浏览器给的', () => {
    const w = mountMsg({ reasoning: 'x' })
    expect(w.find('.think').element.tagName).toBe('DETAILS')
  })

  it('summary 显示"思考过程"标签', () => {
    const w = mountMsg({ reasoning: 'x' })
    expect(w.find('.think-label').text()).toBe('思考过程')
  })

  it('显示字符数, 折叠时也能看出体量', () => {
    const w = mountMsg({ reasoning: 'a'.repeat(120) })
    expect(w.find('.think-meta').text()).toBe('120 字')
  })

  it('超过 1000 字用 k 表示', () => {
    const w = mountMsg({ reasoning: 'a'.repeat(2500) })
    expect(w.find('.think-meta').text()).toBe('2.5k 字')
  })

  it('thinking 按纯文本显示, 不渲染 Markdown', () => {
    // 思考过程里常有未成形的 Markdown, 渲染出来会变成错误的格式
    const raw = '**not bold** `not code`'
    const w = mountMsg({ reasoning: raw })
    expect(w.find('.think-body').text()).toBe(raw)
    expect(w.find('.think-body').element.innerHTML).not.toContain('<strong>')
  })

  it('thinking 内容不出现在正文里', () => {
    const w = mountMsg({ content: '答案', reasoning: '思考' })
    const text = w.find('.text.md').text()
    expect(text).toBe('答案')
    expect(text).not.toContain('思考')
  })

  it('思考块在正文之前', () => {
    const w = mountMsg({ content: '答案', reasoning: '思考' })
    const html = w.html()
    expect(html.indexOf('class="think"')).toBeLessThan(html.indexOf('class="text md"'))
  })
})

describe('只有 reasoning 没有正文的消息', () => {
  it('不渲染空气泡', () => {
    // 带 thinking 的回合会先产出一条 content 为空的 AI 消息。
    // 无差别渲染 .text.md 会得到一个空气泡, 看着像"回复丢了"。
    const w = mount(MessageItem, {
      props: {
        message: { id: 'm1', role: 'assistant', type: 'text', content: '', reasoning: '想了一下' },
      },
    })
    expect(w.find('.text.md').exists()).toBe(false)
    expect(w.find('.think').exists()).toBe(true)
  })

  it('有正文时正常渲染', () => {
    const w = mount(MessageItem, {
      props: {
        message: { id: 'm1', role: 'assistant', type: 'text', content: '答案', reasoning: '想了一下' },
      },
    })
    expect(w.find('.text.md').exists()).toBe(true)
    expect(w.find('.think').exists()).toBe(true)
  })
})
