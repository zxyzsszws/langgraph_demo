/**
 * 未知命令必须吭声。
 *
 * 实测的坑: `/pdf-tools`（技能名，不是命令）发出去后前端**毫无反应** ——
 * `if (r.handled && r.output)` 不成立就什么都不做。用户只能猜是没实现、
 * 还是坏了。静默失败比报错更难查。
 *
 * 更糟的是这很常见: 技能和命令长得一样（都是斜杠 + 名字），自然会混。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import App from '../src/App.vue'

const jsonRes = (data) => ({ ok: true, status: 200, json: async () => data, text: async () => '' })

function mockApi({ skills = [], commandReply = { handled: false } } = {}) {
  const calls = []
  global.fetch = vi.fn(async (url, opts) => {
    const u = String(url)
    calls.push(u)
    if (u.includes('/api/skills')) return jsonRes({ skills })
    if (u.includes('/api/commands')) return jsonRes(commandReply)
    if (u.includes('/api/models')) return jsonRes({ models: [] })
    if (u.includes('/api/modes')) return jsonRes({ modes: [] })
    if (u.includes('/api/tools')) return jsonRes({ tools: [] })
    if (u.includes('/api/workspaces')) return jsonRes({ workspaces: [] })
    if (u.includes('/api/sessions')) return jsonRes({ sessions: [] })
    if (u.includes('/api/health')) return jsonRes({ cwd: '/x' })
    return jsonRes({})
  })
  return calls
}

async function mountApp() {
  const w = mount(App, { global: { stubs: { teleport: true } } })
  await flushPromises()
  await new Promise((r) => setTimeout(r, 50))
  await flushPromises()
  return w
}

describe('未知命令的反馈', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('技能名当命令打时，提示正确写法', async () => {
    mockApi({
      skills: [{ name: 'pdf-tools', description: 'PDF' }],
      commandReply: { handled: false },
    })
    const w = await mountApp()
    const composer = w.findComponent({ name: 'Composer' })
    expect(composer.exists()).toBe(true)
    await composer.vm.$emit('command', '/pdf-tools')
    await flushPromises()

    const notes = w.findAll('.sysnote')
    const texts = notes.map((n) => n.text())
    expect(texts.some((t) => t.includes('技能') && t.includes('/skill:pdf-tools'))).toBe(true)
  })

  it('完全不认识的名字提示未知命令', async () => {
    mockApi({ skills: [], commandReply: { handled: false } })
    const w = await mountApp()
    const composer = w.findComponent({ name: 'Composer' })
    expect(composer.exists()).toBe(true)
    await composer.vm.$emit('command', '/nonsense')
    await flushPromises()

    const texts = w.findAll('.sysnote').map((n) => n.text())
    expect(texts.some((t) => t.includes('未知命令'))).toBe(true)
  })

  it('成功的命令不产生错误提示', async () => {
    mockApi({ commandReply: { handled: true, output: 'ok', exit_code: 0 } })
    const w = await mountApp()
    const composer = w.findComponent({ name: 'Composer' })
    expect(composer.exists()).toBe(true)
    await composer.vm.$emit('command', '/skill')
    await flushPromises()

    const errs = w.findAll('.sysnote.error').map((n) => n.text())
    expect(errs.some((t) => t.includes('未知命令'))).toBe(false)
  })
})
