<template>
  <div id="session-list">
    <!--
      搜索是刚需而不是锦上添花: 会话按时间排序, 一周后要找"上次那个报错"
      只能靠滚 —— 列表越长越找不到。
    -->
    <div v-if="showSearch" class="sess-search">
      <input
        v-model="query"
        type="search"
        placeholder="搜索会话…"
        @keydown.esc="query = ''"
      />
      <button
        v-if="query"
        class="act clear"
        title="清空搜索"
        @click="query = ''"
      >
        ✕
      </button>
    </div>

    <!--
      归档是"收起"不是"删除"。没有这个开关的话归档等于删除 —— 数据还在
      但用户找不到入口，下次就只会用删除。
    -->
    <label v-if="archivedCount" class="sess-show-arch">
      <input type="checkbox" v-model="showArchived" />
      显示归档（{{ archivedCount }}）
    </label>

    <div v-if="!visible.length" class="sess-empty">
      {{ query ? '没有匹配的会话' : '还没有会话' }}
    </div>
    <div v-else-if="!filtered.length" class="sess-empty">
      没有匹配「{{ query }}」的会话
    </div>

    <div
      v-for="s in visible"
      :key="s.thread_id"
      class="sess"
      :class="{ active: s.thread_id === activeId, archived: s.archived }"
      @click="scheduleOpen(s.thread_id)"
    >
      <div class="sess-acts">
        <button class="act ren" title="重命名" @click.stop="startRename(s)">✎</button>
        <button
          v-if="!s.archived"
          class="act arc"
          title="归档"
          @click.stop="$emit('archive', s.thread_id, true)"
        >
          ▣
        </button>
        <button
          v-else
          class="act unarc"
          title="取消归档"
          @click.stop="$emit('archive', s.thread_id, false)"
        >
          ▤
        </button>
        <button class="act del" title="删除会话" @click.stop="$emit('remove', s.thread_id)">
          ✕
        </button>
      </div>

      <input
        v-if="editingId === s.thread_id"
        ref="editInput"
        v-model="draft"
        class="sess-rename"
        placeholder="会话名称…"
        @click.stop
        @keydown.enter.prevent="commit(s)"
        @keydown.esc.prevent="cancel"
        @blur="commit(s)"
      />
      <div v-else class="sess-title" :title="title(s)" @dblclick.stop="startRename(s)">
        {{ title(s) }}
      </div>

      <div class="sess-meta">
        <span class="badge" :class="s.mode">{{ s.agent_profile || 'build' }}</span>
        <span>{{ s.message_count || 0 }} 条</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref } from 'vue'

const props = defineProps({
  sessions: { type: Array, default: () => [] },
  activeId: { type: String, default: '' },
  // 工作区树里每个组各放一个搜索框会很吵 —— 由外层统一提供
  showSearch: { type: Boolean, default: true },
})
const emit = defineEmits(['open', 'rename', 'remove', 'archive'])

const editingId = ref('')
const draft = ref('')
const editInput = ref(null)
const query = ref('')
const showArchived = ref(false)

const archivedCount = computed(
  () => props.sessions.filter((s) => s.archived).length
)

/**
 * Visible rows.
 *
 * Archived entries are hidden unless asked for -- otherwise the list is
 * dominated by sessions the user already decided to shelve.
 */
const visible = computed(() =>
  showArchived.value
    ? filtered.value
    : filtered.value.filter((s) => !s.archived)
)

const title = (s) => s.title || '(未命名)'

/**
 * Filter by title or id.
 *
 * Matching the id too: after a failed run the title is often still empty,
 * so title-only search looks broken exactly when you most want to find the
 * session that just misbehaved.
 */
const filtered = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return props.sessions
  return props.sessions.filter(
    (s) =>
      (s.title || '').toLowerCase().includes(q) ||
      s.thread_id.toLowerCase().includes(q)
  )
})

/**
 * Delay the open on click.
 *
 * Opening immediately re-renders the list, so the *second* click of a
 * double-click lands on a brand new element and `dblclick` never fires --
 * double-click-to-rename was simply broken. The cost is 250ms on single
 * clicks, which is imperceptible; the benefit is that rename works at all.
 */
let openTimer = null
function scheduleOpen(id) {
  clearTimeout(openTimer)
  openTimer = setTimeout(() => emit('open', id), 250)
}

async function startRename(s) {
  if (editingId.value) return
  clearTimeout(openTimer)
  editingId.value = s.thread_id
  draft.value = s.title || ''
  await nextTick()
  const el = Array.isArray(editInput.value) ? editInput.value[0] : editInput.value
  el?.focus()
  el?.select()
}

function cancel() {
  editingId.value = ''
}

function commit(s) {
  if (editingId.value !== s.thread_id) return
  editingId.value = ''
  const next = draft.value.trim()
  // No-op edits should not hit the API -- avoids pointless request storms
  // from blur firing after Enter already committed.
  if (next === (s.title || '')) return
  emit('rename', { threadId: s.thread_id, title: next })
}
</script>
