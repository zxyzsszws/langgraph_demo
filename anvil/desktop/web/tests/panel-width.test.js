/**
 * 面板宽度的边界与持久化。
 *
 * 为什么单独一个文件
 * ==================
 *
 * 左侧栏（``useSidebarWidth``）和右侧抽屉（``lib/panelWidth.js``）
 * 是**两套**实现 —— 因为右侧是 Element 的 el-drawer，它的宽度由
 * Element 自己管（``size`` 属性 + ``resizable``），我们只能在边上
 * 加约束和持久化。
 *
 * 但两边的**边界语义必须一致**，否则会出现「侧栏能拖到 180，
 * 面板只能拖到 440」这种没道理的不一致。
 *
 * 最容易错的地方
 * ==============
 *
 * **越界的数字不是坏值。**
 *
 * 拖动时会算出越界的中间值 —— 从 380px 往左拖 400px，中间值是
 * -20。那不是「数据坏了」，是「拖过头了」，应该夹到下限。
 *
 * 当成坏值处理的话（``n <= 0`` 就返回默认值），侧栏会**弹回默认
 * 宽度** —— 拖到底反而变宽了，方向完全是反的。
 *
 * 真正的坏值只有 null / undefined / 空串 / NaN / Infinity。
 */
import { describe, expect, it, beforeEach } from 'vitest'
import {
  clampWidth,
  readStoredWidth,
  MIN_WIDTH,
  MAX_WIDTH,
  DEFAULT_WIDTH,
} from '../src/composables/useSidebarWidth'
import {
  clampPanelWidth,
  maxPanelWidth,
  readPanelWidth,
  savePanelWidth,
  MIN_PANEL_WIDTH,
  MAX_PANEL_WIDTH,
  MAIN_MIN_WIDTH,
} from '../src/lib/panelWidth'

beforeEach(() => {
  window.localStorage.clear()
  document.documentElement.style.removeProperty('--sidebar-width')
  document.documentElement.style.removeProperty('--btw-panel-width')
  document.documentElement.style.removeProperty('--ctx-panel-width')
  document.documentElement.style.removeProperty('--sub-panel-width')
})

describe('clampWidth — 左侧栏边界', () => {
  it('把宽度夹在 [MIN, MAX] 之间', () => {
    expect(clampWidth(10)).toBe(MIN_WIDTH)
    expect(clampWidth(9999)).toBe(MAX_WIDTH)
    expect(clampWidth(300)).toBe(300)
  })

  it('null / undefined / 空串回默认值', () => {
    // Number(null) 是 0，Number('') 也是 0 —— 都「有限」，
    // 所以必须显式排掉，不然 null 会变成 MIN_WIDTH。
    expect(clampWidth(null)).toBe(DEFAULT_WIDTH)
    expect(clampWidth(undefined)).toBe(DEFAULT_WIDTH)
    expect(clampWidth('')).toBe(DEFAULT_WIDTH)
    expect(clampWidth(NaN)).toBe(DEFAULT_WIDTH)
    expect(clampWidth(Infinity)).toBe(DEFAULT_WIDTH)
  })

  it('越界的数字夹到边界, 不是默认值', () => {
    /*
      拖动时会算出越界的中间值（往左拖过头 = 负数）。
      那是「拖过头了」，该夹到下限，而不是弹回默认值。
    */
    expect(clampWidth(-20)).toBe(MIN_WIDTH)
    expect(clampWidth(-1)).toBe(MIN_WIDTH)
    expect(clampWidth(0)).toBe(MIN_WIDTH)
  })

  it('取整', () => {
    expect(clampWidth(300.4)).toBe(300)
    expect(clampWidth(300.6)).toBe(301)
  })
})

describe('readStoredWidth — 左侧栏持久化', () => {
  it('没有存过时用默认值', () => {
    expect(readStoredWidth()).toBe(DEFAULT_WIDTH)
  })

  it('读回存过的宽度', () => {
    window.localStorage.setItem('anvil.sidebarWidth', '340')
    expect(readStoredWidth()).toBe(340)
  })

  it('存了越界值会被夹住', () => {
    window.localStorage.setItem('anvil.sidebarWidth', '99999')
    expect(readStoredWidth()).toBe(MAX_WIDTH)
    window.localStorage.setItem('anvil.sidebarWidth', '-5')
    expect(readStoredWidth()).toBe(MIN_WIDTH)
  })

  it('存了坏值回到默认值', () => {
    window.localStorage.setItem('anvil.sidebarWidth', 'not-a-number')
    expect(readStoredWidth()).toBe(DEFAULT_WIDTH)
  })
})

describe('clampPanelWidth — 右侧面板边界', () => {
  it('把宽度夹在 [MIN, MAX] 之间', () => {
    expect(clampPanelWidth(10)).toBe(MIN_PANEL_WIDTH)
    expect(clampPanelWidth(99999)).toBe(MAX_PANEL_WIDTH)
    expect(clampPanelWidth(500)).toBe(500)
  })

  it('null / undefined / 空串回 fallback', () => {
    expect(clampPanelWidth(null, 520)).toBe(520)
    expect(clampPanelWidth(undefined, 520)).toBe(520)
    expect(clampPanelWidth('', 520)).toBe(520)
    expect(clampPanelWidth(NaN, 520)).toBe(520)
  })

  it('越界的数字夹到边界, 不是 fallback', () => {
    // 跟左侧栏同一个语义
    expect(clampPanelWidth(-50, 520)).toBe(MIN_PANEL_WIDTH)
    expect(clampPanelWidth(0, 520)).toBe(MIN_PANEL_WIDTH)
  })
})

describe('maxPanelWidth — 上限要给主区留位置', () => {
  it('视口宽时用硬上限', () => {
    expect(maxPanelWidth(4000)).toBe(MAX_PANEL_WIDTH)
  })

  it('视口窄时给主区留 420px', () => {
    // 800px 视口 -> 面板最多 380px
    expect(maxPanelWidth(800)).toBe(800 - MAIN_MIN_WIDTH)
  })

  it('视口极窄时不低于下限', () => {
    // 500px 视口 -> 80px，但下限是 320
    expect(maxPanelWidth(500)).toBe(MIN_PANEL_WIDTH)
  })

  it('视口宽度无效时用硬上限', () => {
    expect(maxPanelWidth(0)).toBe(MAX_PANEL_WIDTH)
    expect(maxPanelWidth(NaN)).toBe(MAX_PANEL_WIDTH)
  })
})

describe('readPanelWidth / savePanelWidth — 右侧面板持久化', () => {
  it('没有存过时用 fallback', () => {
    expect(readPanelWidth('btw', 440)).toBe(440)
  })

  it('存取往返', () => {
    savePanelWidth('btw', 560)
    expect(readPanelWidth('btw', 440)).toBe(560)
  })

  it('不同面板各存各的', () => {
    // 上下文面板想宽的，同时用窄的旁路问答 —— 这是合理的
    savePanelWidth('context', 620)
    savePanelWidth('btw', 400)
    expect(readPanelWidth('context', 520)).toBe(620)
    expect(readPanelWidth('btw', 440)).toBe(400)
  })

  it('存了越界值会被夹住', () => {
    window.localStorage.setItem('anvil.panelWidth.btw', '99999')
    expect(readPanelWidth('btw', 440)).toBe(MAX_PANEL_WIDTH)
  })

  it('存了坏值回到 fallback', () => {
    window.localStorage.setItem('anvil.panelWidth.btw', 'oops')
    expect(readPanelWidth('btw', 440)).toBe(440)
  })
})
