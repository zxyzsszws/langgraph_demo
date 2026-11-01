/**
 * 未绑定工作区的会话必须可见。
 *
 * 实测的坑: workspace 功能上线前创建的会话没有 `workspace_id`。侧栏按
 * workspaces 遍历渲染, 所以它们在任何组里都找不到 —— 库里还在、接口还
 * 返回、界面上完全看不见。
 *
 * 后果不是"少显示几行": 用户看不到就没法删, 以为删干净了, 但数据还在。
 * 如果它正好是上次打开的那个 (前端会恢复), 进页面就会看到一堆消息,
 * 而侧栏里找不到是哪条会话。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import WorkspaceList from '../src/components/WorkspaceList.vue'

const ws = [{ workspace_id: 'ws-1', name: 'proj', path: 'D:/proj' }]

function mountList(sessions) {
  return mount(WorkspaceList, {
    props: { workspaces: ws, sessions, activeId: '' },
  })
}

const orphan = { thread_id: 't-old', title: 'hi', workspace_id: '' }
const bound = { thread_id: 't-new', title: 'hello', workspace_id: 'ws-1' }

describe('未绑定工作区的会话', () => {
  /*
   * 结构换成了 `.ws-orphan` + el-tag：
   *   - 组本身是 `.ws-orphan`（不再是 `.ws.orphan`）
   *   - 计数是 el-tag（不再有 `.ws-count` 这个 span）
   *
   * 断言的内容没变：这个组存在、名字对、计数对、里面的会话能渲染。
   */
  it('显示在专门的分组里', () => {
    const w = mountList([orphan])
    expect(w.find('.ws-orphan').exists()).toBe(true)
    expect(w.find('.ws-orphan .ws-name').text()).toBe('未绑定工作区')
  })

  it('计数正确', () => {
    const w = mountList([orphan, { ...orphan, thread_id: 't-old2' }])
    expect(w.find('.ws-orphan .el-tag').text()).toBe('2')
  })

  it('会话本身可渲染 —— 用户能点开和删除', () => {
    const w = mountList([orphan])
    expect(w.text()).toContain('hi')
  })

  it('没有孤儿时不渲染这一组', () => {
    const w = mountList([bound])
    expect(w.find('.ws-orphan').exists()).toBe(false)
  })

  it('不干扰正常分组的计数', () => {
    const w = mountList([orphan, bound])
    // ws-1 只有一个会话, 孤儿不混进去。
    // 取正常组（不在 .ws-orphan 里）下面那个 el-tag。
    const normal = w.findAll('.el-collapse-item .el-tag')
    expect(normal.map((t) => t.text())).toContain('1')
  })

  it('orphanSessions 只含有空 workspace_id 的', () => {
    // 通过渲染结果反推: 两个会话分在两个组 —— 孤儿组一个 tag，
    // 正常组一个 tag。
    const w = mountList([orphan, bound])
    expect(w.find('.ws-orphan .el-tag').text()).toBe('1')
    expect(w.findAll('.el-collapse-item .el-tag').map((t) => t.text())).toContain('1')
  })
})
