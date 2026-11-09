/**
 * DirectoryPicker tests.
 *
 * The picker replaced a `prompt()` that asked the user to type an absolute
 * path. That was the worst option: a typo only surfaced at the first tool
 * call, far from the actual mistake.
 */
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import DirectoryPicker from '../src/components/DirectoryPicker.vue'

const payload = {
  path: 'D:\\proj',
  parent: 'D:\\',
  entries: [
    { name: 'anvil', path: 'D:\\proj\\anvil' },
    { name: 'docs', path: 'D:\\proj\\docs' },
  ],
  roots: ['D:\\'],
}

function mockApi(impl) {
  vi.stubGlobal('fetch', vi.fn(impl))
}

const okJson = (body) => Promise.resolve({
  ok: true,
  status: 200,
  json: () => Promise.resolve(body),
})

/*
 * el-dialog 把内容 teleport 到 body，所以断言要查 document。
 *
 * 断言强度不变：仍然验证"列出子目录""显示当前路径""选中后发 pick"
 * "失败时显示错误"这些行为，只是换了查询范围。
 */
async function mountPicker(props = {}) {
  const w = mount(DirectoryPicker, { attachTo: document.body, props: { visible: true, ...props } })
  // 对话框是异步挂载 + 异步取数的。footer（含"用这个目录"按钮）比正文
  // 晚一帧渲染，所以等到主按钮真的出现为止，而不是等 `.picker-path`。
  for (let i = 0; i < 60; i++) {
    await flushPromises()
    if (primaryBtn()) break
    await new Promise((r) => setTimeout(r, 10))
  }
  return w
}

/** 去 body 里查。 */
const q = (sel) => document.querySelector(sel)
const qa = (sel) => [...document.querySelectorAll(sel)]

/** 「用这个目录」按钮 —— el-button 的 disabled 在内层 <button> 上。 */
function primaryBtn() {
  return qa('.el-dialog button').find((b) => b.textContent.includes('用这个目录'))
}

describe('DirectoryPicker', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    mockApi(() => okJson(payload))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    document.body.innerHTML = ''
  })

  it('renders nothing when hidden', async () => {
    const w = await mountPicker({ visible: false })
    expect(q('.el-dialog')).toBeNull()
    expect(w.find('.picker-path').exists()).toBe(false)
  })

  it('lists sub-directories', async () => {
    await mountPicker()
    const rows = qa('.picker-row')
    expect(rows).toHaveLength(2)
    expect(rows[0].textContent).toContain('anvil')
  })

  it('shows the current path', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    expect(w.find('.picker-foot .cur').text()).toBe('D:\\proj')
  })

  it('disables "use this directory" without a path', async () => {
    mockApi(() => okJson({ path: '', parent: null, entries: [] }))
    await mountPicker()
    const btn = primaryBtn()
    expect(btn).toBeTruthy()
    expect(btn.disabled).toBe(true)
  })

  it('emits pick with the current path', async () => {
    const w = await mountPicker()
    primaryBtn().click()
    await flushPromises()
    expect(w.emitted('pick')?.[0]).toEqual(['D:\\proj'])
  })

  it('emits close after picking', async () => {
    const w = await mountPicker()
    primaryBtn().click()
    await flushPromises()
    expect(w.emitted('close')).toBeTruthy()
  })

  it('navigates into a directory on click', async () => {
    await mountPicker()
    qa('.picker-row')[0].click()
    await flushPromises()
    const calls = globalThis.fetch.mock.calls.map((c) => c[0])
    expect(calls.some((u) => String(u).includes(encodeURIComponent('D:\\proj\\anvil')))).toBe(true)
  })

  it('shows an error instead of rows when browsing fails', async () => {
    mockApi(() =>
      Promise.resolve({
        ok: false,
        status: 400,
        statusText: 'Bad Request',
        json: () => Promise.resolve({ error: { message: '路径不存在' } }),
      })
    )
    await mountPicker()
    // 错误提示现在是 el-alert
    expect(q('.el-dialog .el-alert').textContent).toContain('路径不存在')
    expect(qa('.picker-row')).toHaveLength(0)
  })

  it('closes on Escape', async () => {
    /*
     * Esc 由 el-dialog 处理（它监听 keydown 并 emit update:modelValue
     * false）。jsdom 里全局派发 keydown 触发不到它内部的焦点处理，
     * 所以这里驱动它真正依赖的契约：那个事件必须被翻译成 close。
     */
    const w = await mountPicker()
    const dlg = w.findComponent({ name: 'ElDialog' })
    dlg.vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(w.emitted('close')).toBeTruthy()
  })

  it('offers a parent entry to go up', async () => {
    await mountPicker()
    const up = q('.picker-path .icon-btn')
    expect(up).toBeTruthy()
    expect(up.disabled).toBe(false)
    up.click()
    await flushPromises()
    const calls = globalThis.fetch.mock.calls.map((c) => c[0])
    expect(calls.some((u) => String(u).includes(encodeURIComponent('D:\\')))).toBe(true)
  })
})
