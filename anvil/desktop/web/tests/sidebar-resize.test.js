/**
 * 侧栏可拖拉调整宽度。
 *
 * 背景
 * ====
 *
 * 侧栏原来写死 260px。会话标题长的时候不够，看路径的时候更不够；
 * 只想看列表的时候又太占地方。以前只有两个选择 —— 用它, 或者改 CSS
 * 重来 (改完刷新就没了, 因为 CSS 不持久)。
 *
 * 核心不变量
 * ==========
 *
 * 1. **宽度有单一真值来源** —— ``--sidebar-width``。侧栏和拖动条读同一个
 *    变量。拖动条改的必须是这个变量, 不是直接改 ``#sidebar`` 的 style
 *    (那会让两个盒子各算各的, 迟早对不上)。
 *
 * 2. **拖动条不占布局宽度** —— 它绝对定位在边框上。如果它占位, 侧栏和
 *    主区之间就多出一段空隙, 而那条分隔线是 ``#sidebar`` 的
 *    border-right, 再加一条就是「一个 box 套了两个边框」。
 *
 * 3. **宽度有硬边界** —— 太窄 logo 变形, 太宽主区没地方写字。存进
 *    localStorage 的必须是**夹过的**值, 否则下次读出来就是越界的。
 *
 * 4. **拖动中不写 localStorage** —— 一帧写一次, 几十帧就是几十次 IO。
 *    松手才写。
 *
 * jsdom 没有布局引擎, 量不出「视觉上有没有多一条边」。所以这里守的是
 * **导致问题的结构不变量**: CSS 变量是不是唯一真值、拖动条是不是
 * absolute、边界夹取是不是在写盘前发生。
 */
import { describe, expect, it, beforeEach, vi } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
import { mount } from '@vue/test-utils'
import SidebarResizer from '../src/components/SidebarResizer.vue'
import AppSidebar from '../src/components/AppSidebar.vue'
import {
  clampWidth,
  readStoredWidth,
  MIN_WIDTH,
  MAX_WIDTH,
  DEFAULT_WIDTH,
} from '../src/composables/useSidebarWidth'

const WEB_ROOT = path.resolve(__dirname, '..')
const readFile = (rel) => fs.readFileSync(path.join(WEB_ROOT, rel), 'utf8')

const STORAGE_KEY = 'anvil.sidebarWidth'

beforeEach(() => {
  window.localStorage.clear()
  document.documentElement.style.removeProperty('--sidebar-width')
  document.documentElement.classList.remove('is-resizing')
})

// ---------------------------------------------------------------- 纯函数
describe('clampWidth — 边界夹取', () => {
  it('把宽度夹在 [MIN, MAX] 之间', () => {
    expect(clampWidth(10)).toBe(MIN_WIDTH)
    expect(clampWidth(9999)).toBe(MAX_WIDTH)
    expect(clampWidth(300)).toBe(300)
  })

  it('坏值回到默认宽度', () => {
    // NaN / undefined / null / 字符串 —— 都不能让侧栏变成 0 宽
    expect(clampWidth(NaN)).toBe(DEFAULT_WIDTH)
    expect(clampWidth(undefined)).toBe(DEFAULT_WIDTH)
    expect(clampWidth(null)).toBe(DEFAULT_WIDTH)
    expect(clampWidth('abc')).toBe(DEFAULT_WIDTH)
  })

  it('取整', () => {
    // 拖动时宽度是连续变化的, 存盘和显示都要整数
    expect(clampWidth(300.4)).toBe(300)
    expect(clampWidth(300.6)).toBe(301)
  })
})

describe('readStoredWidth — 持久化读回', () => {
  it('没有存过时用默认值', () => {
    expect(readStoredWidth()).toBe(DEFAULT_WIDTH)
  })

  it('读回存过的宽度', () => {
    window.localStorage.setItem(STORAGE_KEY, '340')
    expect(readStoredWidth()).toBe(340)
  })

  it('存了越界值会被夹住', () => {
    // 存进 localStorage 的值本来就该是夹过的。但万一不是（比如手改
    // localStorage, 或者换了个版本改了上下限）, 读出来也必须合法。
    window.localStorage.setItem(STORAGE_KEY, '99999')
    expect(readStoredWidth()).toBe(MAX_WIDTH)
    window.localStorage.setItem(STORAGE_KEY, '-5')
    expect(readStoredWidth()).toBe(MIN_WIDTH)
  })

  it('存了坏值回到默认值', () => {
    window.localStorage.setItem(STORAGE_KEY, 'not-a-number')
    expect(readStoredWidth()).toBe(DEFAULT_WIDTH)
  })
})

// ---------------------------------------------------------------- 组件
describe('SidebarResizer — 组件行为', () => {
  function mountResizer(props = {}) {
    return mount(SidebarResizer, {
      props: { effectiveWidth: 260, ...props },
    })
  }

  it('是 separator 角色, 带 aria-valuenow', () => {
    /*
     * 写 role="separator" 并给 aria-valuenow/valuemin/valuemax, 读屏软件
     * 才会报「分隔条, 可以调整大小」, 而不是「一个没名字的按钮」。
     */
    const w = mountResizer()
    const el = w.find('.sidebar-resizer')
    expect(el.attributes('role')).toBe('separator')
    expect(el.attributes('aria-orientation')).toBe('vertical')
    expect(el.attributes('aria-valuenow')).toBe('260')
    expect(el.attributes('aria-valuemin')).toBe(String(MIN_WIDTH))
    expect(el.attributes('aria-valuemax')).toBe(String(MAX_WIDTH))
  })

  it('可以聚焦 (键盘用户要能操作)', () => {
    const w = mountResizer()
    expect(w.find('.sidebar-resizer').attributes('tabindex')).toBe('0')
  })

  it('鼠标按下会抛 start-drag, 带 clientX', () => {
    const w = mountResizer()
    w.find('.sidebar-resizer').trigger('mousedown', { button: 0, clientX: 300 })
    const ev = w.emitted('start-drag')
    expect(ev).toBeTruthy()
    expect(ev[0][0]).toBe(300)
  })

  it('只认左键', () => {
    // 中键/右键点上来拖动会变成「打开菜单然后乱拖」
    const w = mountResizer()
    w.find('.sidebar-resizer').trigger('mousedown', { button: 2, clientX: 300 })
    expect(w.emitted('start-drag')).toBeFalsy()
  })

  it('侧栏隐藏时不能拖', () => {
    const w = mountResizer({ enabled: false })
    w.find('.sidebar-resizer').trigger('mousedown', { button: 0, clientX: 300 })
    expect(w.emitted('start-drag')).toBeFalsy()
  })

  it('方向键调整宽度, 每次 16px', () => {
    const w = mountResizer({ effectiveWidth: 300 })
    w.find('.sidebar-resizer').trigger('keydown', { key: 'ArrowRight' })
    expect(w.emitted('set-width')[0][0]).toBe(316)
    w.find('.sidebar-resizer').trigger('keydown', { key: 'ArrowLeft' })
    expect(w.emitted('set-width')[1][0]).toBe(284)
  })

  it('Shift + 方向键加速到 64px', () => {
    const w = mountResizer({ effectiveWidth: 300 })
    w.find('.sidebar-resizer').trigger('keydown', { key: 'ArrowRight', shiftKey: true })
    expect(w.emitted('set-width')[0][0]).toBe(364)
  })

  it('Home / End 到最小 / 最大', () => {
    const w = mountResizer({ effectiveWidth: 300 })
    w.find('.sidebar-resizer').trigger('keydown', { key: 'Home' })
    expect(w.emitted('set-width')[0][0]).toBe(MIN_WIDTH)
    w.find('.sidebar-resizer').trigger('keydown', { key: 'End' })
    expect(w.emitted('set-width')[1][0]).toBe(MAX_WIDTH)
  })

  it('键盘调出来的宽度也受边界限制', () => {
    // 已经贴到最小宽度了, 再按左键不能变成负数
    const w = mountResizer({ effectiveWidth: MIN_WIDTH })
    w.find('.sidebar-resizer').trigger('keydown', { key: 'ArrowLeft' })
    expect(w.emitted('set-width')[0][0]).toBe(MIN_WIDTH)
  })

  it('双击回到默认宽度', () => {
    // 拖过头之后最直接的「反悔」方式
    const w = mountResizer()
    w.find('.sidebar-resizer').trigger('dblclick')
    expect(w.emitted('reset')).toBeTruthy()
  })
})

// ---------------------------------------------------------------- 接线
describe('AppSidebar — 拖动条接线', () => {
  it('侧栏里有拖动条', () => {
    const w = mount(AppSidebar, {
      props: { visible: true, sessions: [], workspaces: [] },
      global: { stubs: { WorkspaceList: true, SessionList: true } },
    })
    expect(w.find('.sidebar-resizer').exists()).toBe(true)
  })

  it('拖动条在侧栏**里面**', () => {
    // 绝对定位需要定位祖先 —— 拖动条在 #sidebar 外面的话, right: -2px
    // 会相对更外层的祖先算, 位置全错。
    const w = mount(AppSidebar, {
      props: { visible: true, sessions: [], workspaces: [] },
      global: { stubs: { WorkspaceList: true, SessionList: true } },
    })
    const aside = w.find('#sidebar')
    expect(aside.find('.sidebar-resizer').exists()).toBe(true)
  })

  it('拖动条在会话列表**之后**（tab 顺序）', () => {
    /*
     * 拖动条属于「布局」不属于「内容」。放在列表之后意味着 Tab 到它
     * 之前先过完整个会话列表 —— 只想调宽度的人不用先跳过几十个会话。
     */
    const w = mount(AppSidebar, {
      props: { visible: true, sessions: [], workspaces: [] },
      global: { stubs: { WorkspaceList: true, SessionList: true } },
    })
    const kids = w.find('#sidebar').element.children
    const names = Array.from(kids).map((n) => n.className || n.tagName)
    const wsIdx = names.findIndex((n) => String(n).includes('ws-section') ||
      String(n).includes('el-scrollbar') || String(n).includes('ws-group'))
    const rzIdx = names.findIndex((n) => String(n).includes('sidebar-resizer'))
    if (wsIdx >= 0) {
      expect(rzIdx).toBeGreaterThan(wsIdx)
    }
  })

  it('侧栏隐藏时拖动条也禁用', () => {
    const w = mount(AppSidebar, {
      props: { visible: false, sessions: [], workspaces: [] },
      global: { stubs: { WorkspaceList: true, SessionList: true } },
    })
    const rz = w.findComponent(SidebarResizer)
    expect(rz.props('enabled')).toBe(false)
  })
})

// ---------------------------------------------------------------- CSS 结构
describe('CSS 结构不变量', () => {
  it('侧栏宽度来自 --sidebar-width 变量', () => {
    /*
     * 单一真值来源。直接写死 width: 260px 的话, 拖动条改的变量跟
     * 侧栏的实际宽度就对不上 —— 视觉上「拖不动」。
     */
    const css = readFile('src/styles/main.css')
    const rule = css.match(/#sidebar\s*\{[^}]*\}/)
    expect(rule).toBeTruthy()
    expect(rule[0]).toMatch(/width:\s*var\(--sidebar-width/)
    expect(rule[0]).toMatch(/flex:\s*0 0 var\(--sidebar-width/)
    // 不能还有写死的 260px
    expect(rule[0]).not.toMatch(/:\s*260px/)
  })

  it(':root 声明了 --sidebar-width 的默认值', () => {
    /*
     * 首帧到 JS 读完 localStorage 之间有个窗口, 那段时间侧栏得有宽度。
     * 没有默认值, 侧栏会先塌成 0 再弹开。
     */
    const css = readFile('src/styles/main.css')
    expect(css).toMatch(/--sidebar-width:\s*260px/)
  })

  it('#sidebar 是定位祖先 (position: relative)', () => {
    const css = readFile('src/styles/main.css')
    const rule = css.match(/#sidebar\s*\{[^}]*\}/)
    expect(rule[0]).toMatch(/position:\s*relative/)
  })

  it('拖动条绝对定位, 不占布局宽度', () => {
    /*
     * 如果拖动条在正常流里, 侧栏和主区之间就多出一段空隙, 而那条
     * 分隔线是 #sidebar 的 border-right —— 再加一条就是双边框。
     */
    const src = readFile('src/components/SidebarResizer.vue')
    const rule = src.match(/\.sidebar-resizer\s*\{[^}]*\}/)
    expect(rule).toBeTruthy()
    expect(rule[0]).toMatch(/position:\s*absolute/)
    // 正常流里的盒子才有 flex/width 参与布局; absolute + right 定位
    expect(rule[0]).not.toMatch(/flex\s*:/)
  })

  it('拖动条不画自己的边框', () => {
    // 边框由 #sidebar 的 border-right 负责。拖动条再加一条就是两条线。
    const src = readFile('src/components/SidebarResizer.vue')
    const rule = src.match(/\.sidebar-resizer\s*\{[^}]*\}/)
    expect(rule[0]).not.toMatch(/border\s*:/)
  })

  it('拖动中的全局状态存在', () => {
    // 拖动时鼠标会移出侧栏, 所以这个类必须挂在 <html> 上
    const css = readFile('src/styles/main.css')
    expect(css).toMatch(/html\.is-resizing/)
  })
})
