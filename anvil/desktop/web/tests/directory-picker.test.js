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

describe('DirectoryPicker', () => {
  beforeEach(() => {
    mockApi(() => okJson(payload))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('renders nothing when hidden', () => {
    const w = mount(DirectoryPicker, { props: { visible: false } })
    expect(w.find('.picker').exists()).toBe(false)
  })

  it('lists sub-directories', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    const rows = w.findAll('.picker-row')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('anvil')
  })

  it('shows the current path', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    expect(w.find('.picker-foot .cur').text()).toBe('D:\\proj')
  })

  it('disables "use this directory" without a path', () => {
    mockApi(() => okJson({ path: '', parent: null, entries: [] }))
    const w = mount(DirectoryPicker, { props: { visible: true } })
    return flushPromises().then(() => {
      expect(w.find('.btn-primary').attributes('disabled')).toBeDefined()
    })
  })

  it('emits pick with the current path', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    await w.find('.btn-primary').trigger('click')
    expect(w.emitted('pick')?.[0]).toEqual(['D:\\proj'])
  })

  it('emits close after picking', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    await w.find('.btn-primary').trigger('click')
    expect(w.emitted('close')).toBeTruthy()
  })

  it('navigates into a directory on click', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    await w.findAll('.picker-row')[0].trigger('click')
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
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    expect(w.find('.picker-error').text()).toContain('路径不存在')
    expect(w.findAll('.picker-row')).toHaveLength(0)
  })

  it('closes on Escape', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(w.emitted('close')).toBeTruthy()
  })

  it('offers a parent entry to go up', async () => {
    const w = mount(DirectoryPicker, { props: { visible: true } })
    await flushPromises()
    const up = w.find('.picker-path .icon-btn')
    expect(up.attributes('disabled')).toBeUndefined()
    await up.trigger('click')
    await flushPromises()
    const calls = globalThis.fetch.mock.calls.map((c) => c[0])
    expect(calls.some((u) => String(u).includes(encodeURIComponent('D:\\')))).toBe(true)
  })
})
