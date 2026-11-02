/**
 * 结构边框守卫。
 *
 * 背景
 * ====
 *
 * 界面里出现过"一个 box 里套了好几个边框"的问题。最夸张的时候，一个
 * 会话条目外面有 7 层：
 *
 *     ASIDE                          侧栏右边框
 *     └ DIV (#ws-section)            下边框
 *       └ el-collapse                上 + 下边框（Element 自带）
 *         └ el-collapse-item__wrap   下边框（Element 自带）
 *           └ .ws-sessions           左侧树线
 *             └ .sess.active         自己的高亮框
 *               └ el-tag             自己的边框（Element 自带）
 *
 * 根因是两件事叠在一起：
 *
 * 1. **Element 组件按"独立控件"设计** —— 每个都自带 border，照搬下来
 *    就是层层嵌套。
 * 2. **同一批规则在多个文件里重复定义** —— `.sess` 在 main.css 和
 *    SessionList.vue 的 scoped 样式里各写一遍，scoped 赢了，改 main.css
 *    不生效。`.ctx-panel` 更是有 id 版和 class 版两套，只删一个等于没删。
 *
 * jsdom 没有布局引擎，量不出"视觉上有几层边框"，所以这里守的是**导致
 * 该问题的结构不变量**：谁声明了 border、谁重复声明了同一个选择器。
 *
 * 这些测试很粗糙，但它们拦得住"改一处、另一处覆盖回去"这类退化 ——
 * 那正是线上真实发生过的。
 */
import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

const WEB_ROOT = path.resolve(__dirname, '..')
const read = (rel) => fs.readFileSync(path.join(WEB_ROOT, rel), 'utf8')

const MAIN_CSS = read('src/styles/main.css')
const ELEMENT_CSS = read('src/styles/element-theme.css')

/**
 * 把 CSS 切成 `{ head, body }`。同时支持两种写法:
 *
 *   多行块                          单行块
 *   .a {                →          .a { color: red; }
 *     color: red;
 *   }
 *
 * `main.css` 里两种都有。只认多行的解析器会漏掉单行规则，于是一个
 * 真实存在的 `border` 声明看不到 —— 反向守卫测试就形同虚设。
 */
function parseRules(css) {
  const out = []
  const src = css.replace(/\/\*[\s\S]*?\*\//g, '') // 去掉注释
  let i = 0
  while (i < src.length) {
    const open = src.indexOf('{', i)
    if (open < 0) break
    const close = src.indexOf('}', open)
    if (close < 0) break
    out.push({
      head: src.slice(i, open).trim(),
      body: src.slice(open + 1, close),
    })
    i = close + 1
  }
  return out
}

/**
 * 抽出某个选择器的所有声明块。
 *
 * 返回数组而不是单块 —— "同一个选择器出现了几次"本身就是要测的东西。
 */
function blocks(css, selector) {
  return parseRules(css)
    .filter((r) =>
      r.head
        .split(',')
        .map((p) => p.trim())
        .includes(selector)
    )
    .map((r) => r.body)
}

describe('Element 组件的结构边框', () => {
  it('折叠面板不画边框', () => {
    // el-collapse 包住整个左侧列表。它两侧本来就有侧栏边和会话树线，
    // 再加上下边框就是三道线框同一块区域。
    const all = ELEMENT_CSS
    expect(all).toMatch(/\.el-collapse[^{]*\{[^}]*border:\s*0/s)
  })

  it('折叠项的 header 和 wrap 也不画边框', () => {
    expect(ELEMENT_CSS).toMatch(
      /\.el-collapse-item__header[\s\S]{0,200}?\.el-collapse-item__wrap[^{]*\{[^}]*border:\s*0/
    )
  })

  it('输入框只有一层描边（wrapper 的 inset 阴影）', () => {
    // 内层 input 再画一圈 border 就是双线
    const inner = blocks(ELEMENT_CSS, 'html .el-input__inner')
    expect(inner.length).toBe(1)
    expect(inner[0]).toMatch(/border:\s*0/)

    // 描边由 wrapper 负责
    const wrapper = blocks(ELEMENT_CSS, 'html .el-input__wrapper')
    expect(wrapper.length).toBe(1)
    expect(wrapper[0]).toMatch(/box-shadow:[^;]*inset/)
  })

  it('多行输入的外壳不画框', () => {
    const ta = blocks(ELEMENT_CSS, 'html .el-textarea')
    expect(ta.length).toBe(1)
    expect(ta[0]).toMatch(/border:\s*0/)
  })

  it('标签和实色按钮不画边框', () => {
    expect(blocks(ELEMENT_CSS, 'html .el-tag')[0]).toMatch(/border:\s*0/)
    expect(blocks(ELEMENT_CSS, 'html .el-button--primary')[0]).toMatch(
      /border:\s*0/
    )
  })

  it('下拉框只保留 wrapper 的描边', () => {
    // Element 的 .el-select 外壳自带 border，wrapper 又用 inset 画一道，
    // 同色同宽叠在一起就是双线
    const sel = blocks(ELEMENT_CSS, 'html .el-select')
    expect(sel.length).toBe(1)
    expect(sel[0]).toMatch(/border:\s*0/)
  })
})

describe('项目自己的边框', () => {
  it('.ws 不画边框', () => {
    // 原来写 `border: 1px solid transparent` 给选中态占位，代价是永远
    // 占着 2px。选中态只换背景色就够了。
    const b = blocks(MAIN_CSS, '.ws')
    expect(b.length).toBe(1)
    expect(b[0]).not.toMatch(/border:/)
  })

  it('.sess 不画边框，选中态用背景色 + 左侧竖线', () => {
    const b = blocks(MAIN_CSS, '.sess')
    expect(b.length).toBe(1)
    expect(b[0]).not.toMatch(/border:/)

    // 选中态不能再有 border-color
    const active = blocks(MAIN_CSS, '.sess.active')
    expect(active.length).toBe(1)
    expect(active[0]).not.toMatch(/border/)

    // 竖线用 ::before 画，不占布局宽度
    const line = blocks(MAIN_CSS, '.sess.active::before')
    expect(line.length).toBe(1)
    expect(line[0]).toMatch(/background:\s*var\(--accent\)/)
  })

  it('.ws-sessions 是唯一的层级线', () => {
    const b = blocks(MAIN_CSS, '.ws-sessions')
    expect(b.length).toBe(1)
    expect(b[0]).toMatch(/border-left:\s*1px/)
  })

  it('孤儿组不再套虚线框', () => {
    // 四边虚线框里面还有树线和条目，三层框互相干扰
    const src = read('src/components/WorkspaceList.vue')
    const b = blocks(src, '.ws-orphan')
    expect(b.length).toBe(1)
    expect(b[0]).not.toMatch(/border/)
    // 改用树线颜色区分
    const inner = blocks(src, '.ws-orphan .ws-sessions')
    expect(inner.length).toBe(1)
    expect(inner[0]).toMatch(/border-left-color:\s*var\(--warn\)/)
  })
})

describe('重复定义', () => {
  it('.ctx-panel 不再有 fixed 定位的旧版本', () => {
    /*
     * 组件换成 el-drawer 之后，main.css 里还留着"居中弹窗"时代的
     * `.ctx-panel { position: fixed; left: 50%; width: 940px }`。
     * 它把面板挪到了抽屉外面（抽屉 left=980 w=520，面板 left=280 w=940），
     * 而且还自己画一圈 border + shadow。
     *
     * 注意：这段历史里 id 版（#ctx-panel）和 class 版（.ctx-panel）
     * 同时存在，只删 id 版等于没删。
     */
    const b = blocks(MAIN_CSS, '.ctx-panel')
    expect(b.length).toBe(0)
    expect(blocks(MAIN_CSS, '#ctx-panel').length).toBe(0)
  })

  it('.sess 的布局只在 main.css 定义一次', () => {
    /*
     * SessionList.vue 的 scoped 样式里曾经有一整份 .sess 定义。
     * scoped 优先级更高，于是 main.css 里怎么改都不生效 —— 这正是
     * "改了 expanded 却不生效"那类问题的来源。
     */
    const scoped = read('src/components/SessionList.vue')
    expect(blocks(scoped, '.sess').length).toBe(0)
    expect(blocks(MAIN_CSS, '.sess').length).toBe(1)
  })

  it('.ws-sessions 的布局只在 main.css 定义一次', () => {
    const scoped = read('src/components/WorkspaceList.vue')
    expect(blocks(scoped, '.ws-sessions').length).toBe(0)
    expect(blocks(MAIN_CSS, '.ws-sessions').length).toBe(1)
  })

  it('.ctx-* 的规则不再有两份', () => {
    // main.css 里曾经同时存在缩进版(608-670)和非缩进版(862-930)两份
    const body = blocks(MAIN_CSS, '.ctx-body')
    expect(body.length).toBe(1)
    const note = blocks(MAIN_CSS, '.ctx-note')
    expect(note.length).toBe(1)
  })

  it('不再有 .tool.open 这种废弃类名', () => {
    // 展开态是 .expanded。.open 会和"被拒绝自动展开"混淆。
    expect(blocks(MAIN_CSS, '.tool.open .tool-body').length).toBe(0)
  })
})
