<template>
  <div id="ws-section">
    <div class="ws-head">
      <span>工作区</span>
      <button class="act" title="添加工作区" @click="$emit('add')">+</button>
    </div>

    <div id="ws-list">
      <div v-if="!workspaces.length" class="ws-empty">
        还没有工作区。点 + 选一个目录，之后所有会话都在它下面创建。
      </div>

      <!--
        每个 workspace 是一棵可折叠的树: 会话**属于**工作区, 不是可以
        挂在任何工作区上的独立东西。所以会话列表嵌在工作区里面, 而不是
        两个平级的列表。
      -->
      <!--
        未绑定工作区的会话。

        这是一个真实存在的问题: workspace 功能上线前创建的会话没有
        ``workspace_id``, 而外面这层分包是按 workspace 遍历的 —— 它们
        在任何组里都找不到, 于是在侧栏**完全不可见**。

        后果比“少显示几行”严重得多: 用户看不到就没法删, 于是以为
        “所有会话都删光了”, 但它仍然占着位置。如果它正好是上次打开的
        那个 (前端会恢复), 进页面就会看到一百多条消息。

        丢到最后单独一组, 并明确标出“未绑定”, 比默默隐藏诚实。
      -->
      <div v-if="orphanSessions.length" class="ws-group open">
        <div class="ws orphan">
          <span class="ws-caret">▾</span>
          <span class="ws-name">未绑定工作区</span>
          <span class="ws-count">{{ orphanSessions.length }}</span>
        </div>
        <div class="ws-path">早期创建的会话，可以删除</div>
        <div class="ws-sessions">
          <SessionList
            :sessions="orphanSessions"
            :active-id="activeId"
            :show-search="false"
            @open="$emit('open-session', $event)"
            @rename="$emit('rename-session', $event)"
            @remove="$emit('remove-session', $event)"
            @archive="(id, flag) => $emit('archive-session', id, flag)"
          />
        </div>
      </div>

      <div
        v-for="w in workspaces"
        :key="w.workspace_id"
        class="ws-group"
        :class="{ open: isOpen(w.workspace_id) }"
      >
        <div class="ws" :class="{ on: w.workspace_id === activeId }" @click="toggle(w.workspace_id)">
          <span class="ws-caret">{{ isOpen(w.workspace_id) ? '▾' : '▸' }}</span>
          <span class="ws-name" :title="w.path">{{ w.name }}</span>
          <span v-if="countOf(w.workspace_id)" class="ws-count">{{ countOf(w.workspace_id) }}</span>
          <button
            class="ws-new"
            title="在这个工作区新建会话"
            @click.stop="$emit('new-session', w.workspace_id)"
          >
            +
          </button>
          <button
            class="ws-del"
            title="删除工作区（会话保留）"
            @click.stop="$emit('remove', w.workspace_id)"
          >
            ✕
          </button>
        </div>
        <div class="ws-path" :title="w.path">{{ w.path }}</div>

        <div v-if="isOpen(w.workspace_id)" class="ws-sessions">
          <SessionList
            :sessions="sessionsOf(w.workspace_id)"
            :active-id="activeId"
            :show-search="false"
            @open="$emit('open-session', $event)"
            @rename="$emit('rename-session', $event)"
            @remove="$emit('remove-session', $event)"
            @archive="(id, flag) => $emit('archive-session', id, flag)"
          />
          <div v-if="!sessionsOf(w.workspace_id).length" class="ws-sess-empty">
            这个工作区还没有会话
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import SessionList from './SessionList.vue'

const props = defineProps({
  workspaces: { type: Array, default: () => [] },
  sessions: { type: Array, default: () => [] },
  activeId: { type: String, default: '' },
})
defineEmits([
  'add',
  'remove',
  'new-session',
  'open-session',
  'rename-session',
  'remove-session',
  'archive-session',
])

/**
 * Which groups are expanded.
 *
 * Default-open would hide the whole conversation list inside collapsed rows;
 * default-closed would hide the sessions the user just created. So: everything
 * starts open, and the state is remembered per session lifetime only (not
 * persisted) -- a stale persisted set is worse than re-clicking.
 */
const collapsed = ref(new Set())

const isOpen = (id) => !collapsed.value.has(id)

function toggle(id) {
  const next = new Set(collapsed.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  collapsed.value = next
}

/** Sessions grouped by workspace id, computed once instead of per row. */
const byWorkspace = computed(() => {
  const map = {}
  for (const s of props.sessions) {
    const key = s.workspace_id || ''
    ;(map[key] || (map[key] = [])).push(s)
  }
  return map
})

const sessionsOf = (id) => byWorkspace.value[id] || []
const countOf = (id) => sessionsOf(id).length

/**
 * 没有 ``workspace_id`` 的会话。
 *
 * 它们是 workspace 功能上线前遗留的。以前这里直接丢掉 (因为渲染循环
 * 按 workspaces 遍历), 结果是“库里还在、接口还返回、侧栏看不到” ——
 * 用户以为自己删干净了。
 */
const orphanSessions = computed(() => byWorkspace.value[''] || [])

// 新建会话后自动展开它所在的工作区 —— 否则用户看不到自己刚建的东西
watch(
  () => props.activeId,
  (id) => {
    if (!id) return
    const sess = props.sessions.find((s) => s.thread_id === id)
    const ws = sess?.workspace_id
    if (ws && collapsed.value.has(ws)) toggle(ws)
  }
)
</script>
