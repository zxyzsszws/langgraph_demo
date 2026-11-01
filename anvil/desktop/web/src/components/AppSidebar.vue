<template>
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
  </aside>
</template>

<script setup>
import { computed, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import WorkspaceList from './WorkspaceList.vue'

const props = defineProps({
  visible: { type: Boolean, default: true },
  sessions: { type: Array, default: () => [] },
  workspaces: { type: Array, default: () => [] },
  activeId: { type: String, default: '' },
})

defineEmits([
  'new-session',
  'open-session',
  'rename-session',
  'remove-session',
  'archive-session',
  'add-workspace',
  'remove-workspace',
])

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
