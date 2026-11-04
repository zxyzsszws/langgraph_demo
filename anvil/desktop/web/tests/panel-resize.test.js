/**
 * 右侧面板的可拖拉调整。
 *
 * 为什么不用自己写拖动条
 * ====================
 *
 * Element Plus 的 el-drawer **自带** ``resizable``：
 *
 * - 拖动条（``.el-drawer__dragger``）是 Element 自己渲染的
 * - RTL 方向的定位是对的（``.el-drawer.rtl > .el-drawer__dragger``
 *   是 ``left: 0``）
 * - 拖左变宽、拖右变窄，方向正确
 *
 * 自己写要处理：拖动条的位置（el-drawer 没有这个插槽）、拖动时选中
 * 文字、边界、以及松手后的持久化。前三样 Element 都做好了。
 *
 * Element 缺的两样，我们补
 * ========================
 *
 * 1. **边界**：Element 只夹到 ``[4px, 视口宽]``。4px 是荒谬的下限
 *    （面板只剩一条缝），视口宽是荒谬的上限（主区被挤没）。
 *
 * 2. **持久化**：Element 只管「这一次的拖动」。用户拖到 600px 用了
 *    一下午，下次打开又变回 440px，等于没拖。
 *
 * 关键实现细节
 * ============
 *
 * 宽度由 **CSS 变量**当唯一真值，CSS 里用 ``!important`` 压住
 * Element 写在行内样式上的像素值。
 *
 * 为什么不直接改 DOM 的行内样式：Vue 下一次渲染会用 Element 算出
 * 的值（没夹过边界的）把我们的改动盖回去。变量是我们自己的值，
 * 天然被自己的边界夹住 —— Element 算到 200px，我们夹到 320px，
 * 变量就写 320px。
 */
import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
import { mount } from '@vue/test-utils'
import BtwPanel from '../src/components/BtwPanel.vue'
import SubagentPanel from '../src/components/SubagentPanel.vue'
import ContextPanel from '../src/components/ContextPanel.vue'

const WEB_ROOT = path.resolve(__dirname, '..')
const readFile = (rel) => fs.readFileSync(path.join(WEB_ROOT, rel), 'utf8')

const PANELS = [
  { name: 'btw', comp: BtwPanel, file: 'src/components/BtwPanel.vue', drawer: '.btw-drawer', def: 440 },
  { name: 'subagent', comp: SubagentPanel, file: 'src/components/SubagentPanel.vue', drawer: '.sub-drawer', def: 520 },
  { name: 'context', comp: ContextPanel, file: 'src/components/ContextPanel.vue', drawer: '.ctx-drawer', def: 520 },
]

describe('右侧面板 — resizable 接线', () => {
  for (const p of PANELS) {
    it(`${p.name}: el-drawer 开了 resizable`, () => {
      const src = readFile(p.file)
      // resizable 属性 + resize 事件
      expect(src).toMatch(/<el-drawer[\s\S]*?resizable/)
      expect(src).toMatch(/@resize="onResize"/)
      expect(src).toMatch(/@resize-end="onResizeEnd"/)
    })

    it(`${p.name}: 宽度读 CSS 变量而不是写死`, () => {
      const src = readFile(p.file)
      // size 用 var(--xxx-panel-width)，不是写死的像素
      expect(src).toMatch(/var\(--[a-z-]*panel-width/)
      expect(src).not.toMatch(/size="\d+px"/)
    })

    it(`${p.name}: 拖动时把宽度写进 CSS 变量`, () => {
      /*
        变量才是唯一真值。少这一步的话，界面上的宽度就是 Element
        算出来的原始值 —— 拖过头会缩到 4px，而不是我们的下限。
      */
      const src = readFile(p.file)
      expect(src).toMatch(/setProperty\(\s*'--[a-z-]*panel-width'/)
    })

    it(`${p.name}: 松手时写盘`, () => {
      const src = readFile(p.file)
      expect(src).toMatch(/savePanelWidth\(/)
    })

    it(`${p.name}: 写盘前先夹边界`, () => {
      // 写的是夹过的值 —— 下次读出来才不会越界
      const src = readFile(p.file)
      const m = src.match(/function onResizeEnd[\s\S]*?\n}/)
      expect(m).toBeTruthy()
      expect(m[0]).toMatch(/clampPanelWidth/)
      expect(m[0]).toMatch(/maxPanelWidth/)
    })
  }
})

describe('右侧面板 — CSS 唯一真值', () => {
  it('抽屉宽度由变量控制, 带 !important', () => {
    /*
      !important 是必须的：Element 把算出来的像素值写在**行内样式**上，
      行内样式比样式表优先。不用 !important 的话，Element 的值赢 ——
      我们的边界夹取就完全失效了。
    */
    const css = readFile('src/styles/main.css')
    for (const p of PANELS) {
      const varName = p.drawer.replace('.', '').replace('-drawer', '-panel-width')
      const re = new RegExp(
        p.drawer.replace('.', '\\.') + '\\.el-drawer\\s*\\{[^}]*width:\\s*var\\(--' +
        varName.replace('-', '-') + '[^}]*!important'
      )
      expect(re.test(css), `${p.drawer} 的宽度应由 ${varName} 控制`).toBe(true)
    }
  })

  it(':root 声明了三个面板宽度的默认值', () => {
    // 首帧到 JS 读完 localStorage 之间要有兜底
    const css = readFile('src/styles/main.css')
    expect(css).toMatch(/--btw-panel-width:\s*440px/)
    expect(css).toMatch(/--ctx-panel-width:\s*520px/)
    expect(css).toMatch(/--sub-panel-width:\s*520px/)
  })

  it('抽屉不画自己的边框', () => {
    // 边框由外层负责。抽屉自己再画一条就是双线。
    const css = readFile('src/styles/main.css')
    for (const p of PANELS) {
      const rule = css.match(new RegExp(p.drawer.replace('.', '\\.') + '\\.el-drawer\\s*\\{[^}]*\\}'))
      if (rule) expect(rule[0]).not.toMatch(/border\s*:/)
    }
  })
})

describe('左侧栏 — 拖动条接线', () => {
  it('AppSidebar 里有拖动条', () => {
    const src = readFile('src/components/AppSidebar.vue')
    expect(src).toMatch(/<SidebarResizer/)
  })

  it('App.vue 把宽度接到了 AppSidebar', () => {
    const src = readFile('src/App.vue')
    expect(src).toMatch(/:width="sidebarWidth\.effective\.value"/)
    expect(src).toMatch(/@start-drag="sidebarWidth\.startDrag"/)
  })

  it('useSidebarWidth 写的是同一个 CSS 变量', () => {
    // 单一真值来源：侧栏和拖动条读同一个变量
    const src = readFile('src/composables/useSidebarWidth.js')
    expect(src).toMatch(/setProperty\(\s*'--sidebar-width'/)
  })

  it('拖动中不写 localStorage', () => {
    /*
      一帧写一次，几十帧就是几十次 IO。松手才写。
    */
    const src = readFile('src/composables/useSidebarWidth.js')
    const persist = src.match(/function persist[\s\S]*?\n  }/)
    expect(persist).toBeTruthy()
    // persist 只在 setWidth(save=true) 和 onUp 里调用
    const inMove = src.match(/function onMove[\s\S]*?\n    }/)
    expect(inMove).toBeTruthy()
    expect(inMove[0]).not.toMatch(/persist\(/)
  })
})
