/**
 * 侧栏滚动的结构与样式守卫。
 *
 * 背景：工作区列表曾经出现两条嵌套滚动条，展开会话时侧栏还会抖动。
 *
 * 根因是 `id="ws-list"` 直接写在 `<el-scrollbar>` 上。Vue 会把没声明的
 * attr 穿透到组件**根元素**，而 el-scrollbar 渲染出来的根元素是
 * `.el-scrollbar__view` —— 那个元素装的是**内容**，高度等于内容自然高度。
 * 于是 `#ws-list { overflow-y: auto; flex: 1 }` 全部落在 view 上：
 * view 自己滚一遍，wrap 再滚一遍，同时 flex 又把 view 拉成 2278px 撑破侧栏。
 *
 * jsdom 没有布局引擎，量不出"滚动条有几条"，所以这里守的是**导致该问题的
 * 结构不变量**：id 的位置、以及 CSS 里谁拥有 overflow-y。这两条一旦被改回去，
 * 问题必然复发。
 */
import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
import { mount } from '@vue/test-utils'
import WorkspaceList from '../src/components/WorkspaceList.vue'

const WEB_ROOT = path.resolve(__dirname, '..')
const readFile = (rel) => fs.readFileSync(path.join(WEB_ROOT, rel), 'utf8')

const ws = (id, name) => ({ workspace_id: id, name, path: 'D:/p' })

describe('WorkspaceList — 滚动结构', () => {
  it('id="ws-list" 挂在内层 div 上，不在 el-scrollbar 上', () => {
    /*
     * 如果 id 回到 <el-scrollbar> 元素上，它会被穿透到 __view，
     * 于是所有针对 #ws-list 的尺寸规则都会作用在错误的高度。
     */
    const w = mount(WorkspaceList, {
      props: { workspaces: [ws('w1', 'p')], sessions: [] },
    })
    const el = w.find('#ws-list')
    expect(el.exists()).toBe(true)
    // 关键断言：它不能是 scrollbar 的根，也不能是 __view
    expect(el.classes()).not.toContain('el-scrollbar')
    expect(el.classes()).not.toContain('el-scrollbar__view')
  })

  it('#ws-list 是 .ws-scroll 的后代，而不是包含者', () => {
    const w = mount(WorkspaceList, {
      props: { workspaces: [ws('w1', 'p')], sessions: [] },
    })
    const list = w.find('#ws-list')
    // 向上找，必须能碰到 el-scrollbar；向下找，不能有 el-scrollbar
    let n = list.element.parentElement
    let found = false
    while (n) {
      if (n.classList?.contains('el-scrollbar')) { found = true; break }
      n = n.parentElement
    }
    expect(found).toBe(true)
    expect(list.findAll('.el-scrollbar')).toHaveLength(0)
  })

  it('滚动容器带 .ws-scroll，并被 flex 撑满', () => {
    const w = mount(WorkspaceList, {
      props: { workspaces: [ws('w1', 'p')], sessions: [] },
    })
    expect(w.find('.ws-scroll').exists()).toBe(true)
  })

  it('#ws-list 自己不再声明 overflow-y: auto', () => {
    /*
     * 这是最直接的一条：滚动必须由 el-scrollbar 拥有。CSS 里给
     * #ws-list 加回 overflow-y 就等于恢复双层滚动。
     */
    const css = readFile('src/styles/main.css')
    const rule = css.match(/#ws-list\s*\{[^}]*\}/)
    expect(rule, '#ws-list 规则应存在（用于 min-width）').toBeTruthy()
    expect(rule[0]).not.toMatch(/overflow-y\s*:\s*auto/)
    // flex: 1 属于滚动容器，不属于内容容器
    expect(rule[0]).not.toMatch(/flex\s*:\s*1/)
  })

  it('.ws-scroll 承担 flex:1 + min-height:0 + overflow:hidden', () => {
    const css = readFile('src/styles/main.css')
    const rule = css.match(/\.ws-scroll\s*\{[^}]*\}/)
    expect(rule).toBeTruthy()
    expect(rule[0]).toMatch(/flex\s*:\s*1/)
    // 没有 min-height: 0，flex 子项不会缩到内容高度以下，滚动失效
    expect(rule[0]).toMatch(/min-height\s*:\s*0/)
    expect(rule[0]).toMatch(/overflow\s*:\s*hidden/)
  })
})

describe('WorkspaceList — 悬停按钮不可误点', () => {
  it('隐藏的操作按钮带 pointer-events: none', () => {
    /*
     * 只用 opacity: 0 时按钮**仍然可以点**。用户在标题栏空白处点一下，
     * 以为没反应，实际已经触发了「删除工作区」—— 浏览器实测撞到过：
     * 想新建会话，弹出的是删除确认框。
     */
    const src = readFile('src/components/WorkspaceList.vue')
    const block = src.match(/\.ws-new,\s*\n\s*\.ws-del\s*\{[^}]*\}/)
    expect(block, '.ws-new/.ws-del 的隐藏规则应存在').toBeTruthy()
    expect(block[0]).toMatch(/opacity\s*:\s*0/)
    expect(block[0]).toMatch(/pointer-events\s*:\s*none/)

    // hover 时必须同时恢复两者
    const hover = src.match(/:hover\s+\.ws-new[^{]*\{[^}]*\}/)
    expect(hover).toBeTruthy()
    expect(hover[0]).toMatch(/pointer-events\s*:\s*auto/)
  })
})
