/**
 * MessageBox 样式引入守卫。
 *
 * 背景：确认弹窗「渲染坏了」—— 能弹出、文字也在，但没有背景色（文字
 * 直接压在遮罩上）、没有宽度限制（实测占满 1400px 整个视口宽度）、
 * 没有圆角内边距。
 *
 * 根因：按需引入插件（unplugin-vue-components）只能处理**模板里出现的
 * 标签**。`ElMessageBox` 是函数式 API（`ElMessageBox.confirm(...)`），
 * 从不出现在模板里，插件看不到 —— 组件 JS 被 auto-import 带进来了，
 * 对应的 CSS 却没有被注入。
 *
 * jsdom 不加载真实样式表，所以这里守的是 main.js 里那行显式引入。
 */
import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

const WEB_ROOT = path.resolve(__dirname, '..')
const readSrc = (rel) => fs.readFileSync(path.join(WEB_ROOT, rel), 'utf8')

describe('ElMessageBox 样式', () => {
  it('main.js 显式引入了 message-box 的 css', () => {
    const src = readSrc('src/main.js')
    expect(src).toMatch(/element-plus\/es\/components\/message-box\/style\/css/)
  })

  it('引入顺序在 element-theme.css 之前', () => {
    /*
     * element-theme.css 要把 --el-* 指向项目变量，必须最后加载才能覆盖。
     * 顺序反了会导致弹窗用 Element 的默认灰，和项目配色割裂。
     */
    const src = readSrc('src/main.js')
    const box = src.indexOf('message-box/style/css')
    const theme = src.indexOf('./styles/element-theme.css')
    expect(box).toBeGreaterThan(-1)
    expect(theme).toBeGreaterThan(-1)
    expect(box).toBeLessThan(theme)
  })

  it('构建产物里真的有 el-message-box 规则', () => {
    /*
     * 这条是端到端的：源码引入正确但构建丢了样式的情况也要能抓到。
     * 构建产物提交在仓库里，所以可以直接读。
     */
    const cssDir = path.resolve(WEB_ROOT, '../static/css')
    expect(fs.existsSync(cssDir), '构建产物应存在（npm run build）').toBe(true)
    const all = fs
      .readdirSync(cssDir)
      .filter((f) => f.endsWith('.css'))
      .map((f) => fs.readFileSync(path.join(cssDir, f), 'utf8'))
      .join('\n')
    expect(all).toContain('el-message-box')
  })
})
