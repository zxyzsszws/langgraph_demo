/**
 * 品牌区测试。
 *
 * 侧栏顶部原本是一段纯文字 "anvil web"，现在换成官方标识图。这里守住两件
 * 容易悄悄坏掉的事：
 *
 * 1. 用的是**浅色版**。标识主色是 #202020，界面是深色主题 (#171a21)，
 *    用原色版会完全融进背景 —— 图加载成功了，但用户看不见。
 * 2. 比例不变形。4.71:1 的横图写死 width 会在侧栏变窄时被压扁，而压扁
 *    的表现只是"字母看着怪"，很难联想到 CSS。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AppSidebar from '../src/components/AppSidebar.vue'

const stubs = {
  WorkspaceList: true,
  SessionList: true,
}

function mountSidebar(props = {}) {
  return mount(AppSidebar, {
    props: { visible: true, sessions: [], workspaces: [], ...props },
    global: { stubs },
  })
}

describe('AppSidebar brand', () => {
  it('renders the logo image', () => {
    const w = mountSidebar()
    const img = w.find('img.brand-logo')
    expect(img.exists()).toBe(true)
  })

  it('uses the light logo for the dark theme', () => {
    const w = mountSidebar()
    const src = w.find('img.brand-logo').attributes('src')
    expect(src).toContain('logo-light.png')
    // 原色版是 #202020，在 #171a21 背景上看不见
    expect(src).not.toContain('logo-dark.png')
  })

  it('keeps an alt text', () => {
    // 图挂了也要有字，否则品牌区是一片空白
    const w = mountSidebar()
    expect(w.find('img.brand-logo').attributes('alt')).toBe('anvil')
  })

  it('declares intrinsic size to avoid layout shift', () => {
    // 不给 width/height，图加载前高度是 0，加载后会跳一下
    const w = mountSidebar()
    const img = w.find('img.brand-logo')
    expect(img.attributes('width')).toBe('198')
    expect(img.attributes('height')).toBe('42')
  })

  it('keeps the "web" suffix', () => {
    const w = mountSidebar()
    expect(w.find('.brand span').text()).toBe('web')
  })

  it('still offers the new-session button next to the logo', () => {
    const w = mountSidebar()
    expect(w.find('.btn-new').exists()).toBe(true)
  })

  it('hides the whole sidebar when not visible', () => {
    const w = mountSidebar({ visible: false })
    expect(w.find('#sidebar').classes()).toContain('hidden')
  })
})
