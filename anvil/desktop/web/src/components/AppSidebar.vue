<template>
  <!--
    ``position: relative`` 是拖动条能绝对定位到边框上的前提。
    没有它, 拖动条会相对于更外层的定位祖先定位, 位置就错了。
  -->
  <aside id="sidebar" :class="{ hidden: !visible }">
    <div class="side-head">
      <!--
        用官方标识代替纯文字 "anvil"。原图是横向文字标识（4.71:1），
        所以按固定高度 + 自适应宽度排, 不写死 width —— 否则窄屏下会被
        拉伸变形。alt 保留 "anvil", 图加载失败时至少还有字。
      -->
      <div class="brand">
        <img
          class="brand-logo"
          src="/static/img/logo-light.png"
          alt="anvil"
          width="198"
          height="42"
        />
        <span>web</span>
      </div>
      <el-button type="primary" size="small" class="btn-new" @click="$emit('new-session')">
        + 新建
      </el-button>
    </div>

    <!--
      搜索放在工作区树上方统一处理: 会话嵌在各自的工作区里, 每个组各放一个
      输入框会让侧栏变成一堆重复控件。
    -->
    <div class="sess-search">
      <el-input
        v-model="query"
        size="small"
        placeholder="搜索会话…"
        clearable
        :prefix-icon="Search"
        @keydown.esc="query = ''"
      />
    </div>

    <WorkspaceList
      :workspaces="filteredWorkspaces"
      :sessions="filteredSessions"
      :active-id="activeId"
      @add="$emit('add-workspace')"
      @remove="$emit('remove-workspace', $event)"
      @new-session="$emit('new-session', $event)"
      @open-session="$emit('open-session', $event)"
      @rename-session="$emit('rename-session', $event)"
      @remove-session="$emit('remove-session', $event)"
      @archive-session="(id, flag) => $emit('archive-session', id, flag)"
    />

    <!--
      拖动条。

      它绝对定位在 ``#sidebar`` 的右边框上, 不占布局宽度 —— 所以
      ``#sidebar`` 的 flex-basis 仍然是侧栏的宽度, 不会出现两条边。

      放在 WorkspaceList **之后**而不是之前: 元素顺序决定 tab 顺序,
      拖动条属于「布局」不属于「内容」, 放最后意味着 Tab 到它之前先
      过完整个会话列表 —— 一个只想调宽度的人不用先跳过几十个会话。
    -->
    <SidebarResizer
      :effective-width="width"
      :min-width="minWidth"
      :max-width="maxWidth"
      :enabled="visible"
      @start-drag="onStartDrag"
      @set-width="onSetWidth"
      @reset="onReset"
    />
  </aside>
</template>

<script setup>
import { computed, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import SidebarResizer from './SidebarResizer.vue'
import WorkspaceList from './WorkspaceList.vue'

const props = defineProps({
  visible: { type: Boolean, default: true },
  sessions: { type: Array, default: () => [] },
  workspaces: { type: Array, default: () => [] },
  activeId: { type: String, default: '' },
  /** 当前侧栏宽度（拖动中会变）。 */
  width: { type: Number, default: 260 },
  minWidth: { type: Number, default: 180 },
  maxWidth: { type: Number, default: 520 },
})

const emit = defineEmits([
  'new-session',
  'open-session',
  'rename-session',
  'remove-session',
  'archive-session',
  'add-workspace',
  'remove-workspace',
  'start-drag',
  'set-width',
  'reset-width',
])

/**
 * 拖动条的事件向上抛。
 *
 * 为什么不在组件里自己改宽度: 宽度是**跨组件**的状态 —— CSS 变量要写到
 * ``<html>`` 上, 还要存进 localStorage。AppSidebar 只负责「用户在哪儿按下了
 * 鼠标」, 真正改宽度的逻辑放在 App.vue (那里已经有 ``useSidebarWidth``)。
 */
function onStartDrag(clientX) {
  emit('start-drag', clientX)
}

function onSetWidth(next) {
  emit('set-width', next)
}

function onReset() {
  emit('reset-width')
}

const query = ref('')

/**
 * Filter sessions by title or id.
 *
 * Matching the id too: after a failed run the title is often still empty, so
 * title-only search looks broken exactly when you most want to find the
 * session that just misbehaved.
 */
const filteredSessions = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return props.sessions
  return props.sessions.filter(
    (s) =>
      (s.title || '').toLowerCase().includes(q) ||
      s.thread_id.toLowerCase().includes(q)
  )
})

/**
 * While searching, hide workspaces that end up empty.
 *
 * Keeping every workspace visible with an empty body would bury the matches
 * under a list of headers.
 */
const filteredWorkspaces = computed(() => {
  if (!query.value.trim()) return props.workspaces
  const keep = new Set(filteredSessions.value.map((s) => s.workspace_id))
  return props.workspaces.filter((w) => keep.has(w.workspace_id))
})
</script>
