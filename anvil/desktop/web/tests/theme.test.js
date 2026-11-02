/**
 * 主题系统测试。
 *
 * 主题只做一件事：在 `<html>` 上写 `data-theme`。配色全在 `themes.css`，
 * Element 的变量也指过去，所以这里守的是**切换机制和变量完整性**，
 * 不是具体某个颜色值 —— 后者改配色时天天变，测它只会制造噪音。
 */
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { THEMES, applyTheme, getTheme, initTheme, setTheme } from '../src/lib/theme'
import TopBar from '../src/components/TopBar.vue'

const WEB_ROOT = path.resolve(__dirname, '..')
const readFile = (rel) => fs.readFileSync(path.join(WEB_ROOT, rel), 'utf8')

beforeEach(() => {
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.className = ''
  document.documentElement.style.background = ''
  localStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
  // dropdown 菜单 teleport 到 body，不清会串到下一个用例
  document.body.innerHTML = ''
})

describe('theme.js — 切换', () => {
  it('默认是 dark', () => {
    expect(getTheme()).toBe('dark')
    expect(initTheme()).toBe('dark')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it('切换到每个主题都会写 data-theme', () => {
    for (const t of THEMES) {
      applyTheme(t.id)
      expect(document.documentElement.getAttribute('data-theme')).toBe(t.id)
    }
  })

  it('未知主题退回默认，不会写坏属性', () => {
    /*
     * localStorage 里可能是旧版本留下的、或用户手改的垃圾值。
     * 直接写进 data-theme 会让所有 CSS 变量落空 —— 页面变成无样式
     * 的白底黑字，比退回默认难排查得多。
     */
    applyTheme('purple-neon')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it('始终保留 .dark 类（Element 的变量体系依赖它）', () => {
    for (const t of THEMES) {
      applyTheme(t.id)
      expect(document.documentElement.classList.contains('dark')).toBe(true)
    }
  })

  it('setTheme 会持久化', () => {
    setTheme('sepia')
    expect(localStorage.getItem('anvil.theme')).toBe('sepia')
    expect(getTheme()).toBe('sepia')
  })

  it('initTheme 读回持久化的主题', () => {
    localStorage.setItem('anvil.theme', 'contrast')
    expect(initTheme()).toBe('contrast')
    expect(document.documentElement.getAttribute('data-theme')).toBe('contrast')
  })

  it('initTheme 忽略持久化的非法值', () => {
    localStorage.setItem('anvil.theme', 'not-a-theme')
    expect(initTheme()).toBe('dark')
  })

  it('localStorage 不可用时不崩溃', () => {
    /*
     * 隐私模式 / 某些嵌入式 WebView 会直接抛 SecurityError。
     * 一个存偏好的功能不该让整个应用起不来。
     */
    vi.stubGlobal('localStorage', {
      getItem() {
        throw new Error('SecurityError')
      },
      setItem() {
        throw new Error('SecurityError')
      },
    })
    expect(() => initTheme()).not.toThrow()
    expect(() => setTheme('light')).not.toThrow()
    expect(getTheme()).toBe('light')
  })

  it('同步 <html> 背景和 theme-color', () => {
    /*
     * index.html 的内联脚本在首帧前设了一次根元素背景，切主题时如果不
     * 更新，浅色主题下 <html> 仍是深色 —— body 盖住了看不见，但滚动
     * 回弹、地址栏、打印预览会露出那块深色。
     */
    const meta = document.createElement('meta')
    meta.setAttribute('name', 'theme-color')
    document.head.appendChild(meta)

    setTheme('light')
    expect(document.documentElement.style.background).toContain('247')
    expect(meta.getAttribute('content')).toBe('#f7f8fa')

    setTheme('dark')
    expect(meta.getAttribute('content')).toBe('#0f1115')
    document.head.removeChild(meta)
  })
})

describe('themes.css — 变量完整性', () => {
  const css = readFile('src/styles/themes.css')

  /** 取某个主题块的样式体。 */
  function block(selector) {
    const idx = css.indexOf(selector)
    expect(idx, `找不到 ${selector}`).toBeGreaterThan(-1)
    const start = css.indexOf('{', idx) + 1
    return css.slice(start, css.indexOf('}', start))
  }

  /** 每个主题都必须声明这些变量，漏一个就会串到别的主题去。 */
  const REQUIRED = [
    '--bg',
    '--panel',
    '--panel-2',
    '--panel-3',
    '--border',
    '--text',
    '--muted',
    '--dim',
    '--accent',
    '--ok',
    '--warn',
    '--err',
    '--plan',
    '--build',
    '--tool',
    '--scroll-thumb',
    '--code-bg',
    '--user-bubble',
    '--shadow-lg',
    '--on-accent',
    '--on-danger',
  ]

  for (const t of THEMES) {
    it(`${t.id} 声明了全部必需变量`, () => {
      const body = block(`[data-theme='${t.id}']`)
      const missing = REQUIRED.filter((v) => !body.includes(v + ':'))
      expect(missing, `${t.id} 缺少: ${missing.join(', ')}`).toEqual([])
    })
  }

  it('每个主题的 --bg 与 theme.js 里的一致', () => {
    /*
     * theme.js 的 bg 用于同步 <html> 背景和 theme-color meta，是 CSS 的
     * 一份副本。两处分叉的话，地址栏会和页面背景对不上。
     */
    for (const t of THEMES) {
      const body = block(`[data-theme='${t.id}']`)
      const m = body.match(/--bg:\s*(#[0-9a-fA-F]{6})/)
      expect(m, `${t.id} 没声明 --bg`).toBeTruthy()
      expect(m[1].toLowerCase()).toBe(t.bg.toLowerCase())
    }
  })

  it('index.html 内联脚本的 BG 表和 theme.js 一致', () => {
    /*
     * 内联脚本必须在样式表加载前跑（否则闪白），所以它在 index.html 里
     * 复制了一份背景色。这是唯一能接受"色值写两处"的场景，代价是要有
     * 测试盯着两边同步。
     */
    const html = readFile('public/index.html')
    for (const t of THEMES) {
      expect(html).toContain(`'${t.bg}'`)
    }
  })

  it('默认主题同时作用于 :root 和 [data-theme=dark]', () => {
    // :root 先声明，data-theme 覆盖它；两者都要有 dark 的取值
    expect(css).toMatch(/:root,\s*\n\s*\[data-theme='dark'\]/)
  })
})

describe('element-theme.css — 派生色跟随主题', () => {
  const css = readFile('src/styles/element-theme.css')

  it('主色的深浅变体用 color-mix 派生，而不是硬编码', () => {
    /*
     * 原来这里是六个写死的蓝色（#7db4fa / #9ac6fb / ...），只对默认
     * 深色主题的 #5b9cf8 成立。换主题后按钮 hover、选中态、焦点框
     * 仍是原来的蓝 —— 看起来像没换干净。
     */
    for (const n of [3, 5, 7, 8, 9]) {
      const m = css.match(new RegExp(`--el-color-primary-light-${n}:\\s*([^;]+);`))
      expect(m, `light-${n} 不存在`).toBeTruthy()
      expect(m[1]).toContain('color-mix')
      expect(m[1]).toContain('var(--accent)')
    }
    const dark2 = css.match(/--el-color-primary-dark-2:\s*([^;]+);/)
    expect(dark2[1]).toContain('color-mix')
  })

  it('语义色的浅底也由变量派生', () => {
    for (const key of ['success', 'warning', 'danger', 'error', 'info']) {
      const m = css.match(new RegExp(`--el-color-${key}-light-9:\\s*([^;]+);`))
      expect(m, `${key}-light-9 不存在`).toBeTruthy()
      expect(m[1]).toContain('color-mix')
    }
  })

  it('阴影和遮罩用主题变量，不是写死的黑色', () => {
    expect(css).toMatch(/--el-box-shadow:\s*[^;]*var\(--shadow-lg\)/)
    expect(css).toMatch(/--el-mask-color:\s*[^;]*var\(--bg\)/)
  })

  it('不再有 html.dark 限定的细节修正', () => {
    /*
     * 主题切换靠 data-theme，`html.dark` 始终挂着。样式还用 html.dark
     * 当前缀会让"深色专属"的修正也作用到浅色主题上。
     */
    const prefixed = css.match(/^html\.dark [^{]+ \{/gm) || []
    expect(prefixed, `仍有 ${prefixed.length} 处 html.dark 前缀`).toEqual([])
  })
})

describe('TopBar — 主题选择器', () => {
  const mountBar = (props = {}) =>
    mount(TopBar, {
      props: { themes: THEMES, theme: 'dark', ...props },
    })

  it('显示当前主题名', () => {
    const w = mountBar()
    expect(w.find('.theme-btn').text()).toBe('深色')
  })

  it('未知主题名时退回显示 id，不留空白', () => {
    const w = mountBar({ theme: 'weird' })
    expect(w.find('.theme-btn').text()).toBe('weird')
  })

  /**
   * 展开下拉菜单。
   *
   * el-dropdown 的菜单内容是懒渲染的（内部 v-if），不真正点开就查不到
   * DOM。它注册的是 click 事件，trigger('click') 就够，不需要模拟
   * hover 或延长等待。
   */
  async function openMenu(w) {
    await w.find('.theme-btn').trigger('click')
    for (let i = 0; i < 20; i++) {
      await nextTick()
      if (document.querySelector('[data-theme-opt]')) break
      await new Promise((r) => setTimeout(r, 10))
    }
    // 菜单 teleport 到 body，必须从 document 查
    return [...document.querySelectorAll('[data-theme-opt]')]
  }

  it('列出全部主题', async () => {
    /*
     * 查 DOM 而不是 findComponent：Element 的 dropdown-menu 和
     * dropdown-item 内部共用渲染结构，按 name 找会同时命中菜单本身。
     */
    const items = await openMenu(mountBar())
    expect(items).toHaveLength(THEMES.length)
    expect(items.map((i) => i.getAttribute('data-theme-opt'))).toEqual(THEMES.map((t) => t.id))
  })

  it('选择主题时向父组件发 set-theme', async () => {
    /*
     * 不 mock ElDropdown —— 直接驱动它的 command 事件，测的是
     * "选中的值会被转发出去"这个契约。
     */
    const w = mountBar()
    const dd = w.findComponent({ name: 'ElDropdown' })
    dd.vm.$emit('command', 'sepia')
    expect(w.emitted('set-theme')?.[0]).toEqual(['sepia'])
  })

  it('当前主题有选中标记', async () => {
    const items = await openMenu(mountBar({ theme: 'light' }))
    const on = items.filter((i) => i.classList.contains('on'))
    expect(on).toHaveLength(1)
    expect(on[0].getAttribute('data-theme-opt')).toBe('light')
  })
})
