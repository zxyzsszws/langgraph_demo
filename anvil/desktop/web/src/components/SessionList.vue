<template>
  <div id="session-list">
    <!--
      搜索是刚需而不是锦上添花: 会话按时间排序, 一周后要找"上次那个报错"
      只能靠滚 —— 列表越长越找不到。

      el-input 的 clearable 替掉了自绘的清空按钮；Esc 清空仍保留，
      因为这是键盘用户的习惯路径（Element 只处理清除图标）。
      `.sess-search` 类名保留：测试与父级的样式都靠它定位。
    -->
    <div v-if="showSearch" class="sess-search">
      <el-input
        v-model="query"
        size="small"
        placeholder="搜索会话…"
        clearable
        :prefix-icon="Search"
        @keydown.esc="query = ''"
      />
    </div>

    <!--
      归档是"收起"不是"删除"。没有这个开关的话归档等于删除 —— 数据还在
      但用户找不到入口，下次就只会用删除。
    -->
    <el-checkbox
      v-if="archivedCount"
      v-model="showArchived"
      class="sess-show-arch"
      size="small"
    >
      显示归档（{{ archivedCount }}）
    </el-checkbox>

    <div v-if="!visible.length" class="sess-empty">
      {{ query ? `没有匹配「${query}」的会话` : '还没有会话' }}
    </div>

    <div
      v-for="s in visible"
      :key="s.thread_id"
      class="sess"
      :class="{ active: s.thread_id === activeId, archived: s.archived }"
      @click="scheduleOpen(s.thread_id)"
    >
      <div class="sess-acts">
        <el-button text size="small" class="act ren" title="重命名" @click.stop="startRename(s)">
          ✎
        </el-button>
        <el-button
          v-if="!s.archived"
          text
          size="small"
          class="act arc"
          title="归档"
          @click.stop="$emit('archive', s.thread_id, true)"
        >
          ▣
        </el-button>
        <el-button
          v-else
          text
          size="small"
          class="act unarc"
          title="取消归档"
          @click.stop="$emit('archive', s.thread_id, false)"
        >
          ▤
        </el-button>
        <el-button
          text
          size="small"
          class="act del"
          title="删除会话"
          @click.stop="$emit('remove', s.thread_id)"
        >
          ✕
        </el-button>
      </div>

      <el-input
        v-if="editingId === s.thread_id"
        ref="editInput"
        v-model="draft"
        class="sess-rename"
        size="small"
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
        <el-tag size="small" :type="s.agent_profile === 'plan' ? 'warning' : 'success'" effect="dark" class="badge">
          {{ s.agent_profile || 'build' }}
        </el-tag>
        <span>{{ s.message_count || 0 }} 条</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'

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
  // el-input 的内层才是真正的 <input>，聚焦时要往下取
  el?.focus?.()
  el?.select?.()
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

<style scoped>
#session-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.sess-search {
  padding: 4px 2px 6px;
}

.sess-show-arch {
  padding: 2px 4px 6px;
}

.sess-empty {
  color: var(--dim);
  font-size: 12px;
  padding: 12px 8px;
  text-align: center;
}

.sess {
  position: relative;
  padding: 7px 10px;
  border-radius: 6px;
  cursor: pointer;
  border: 1px solid transparent;
}

.sess:hover {
  background: var(--panel-2);
}

.sess.active {
  background: var(--el-color-primary-light-9);
  border-color: var(--accent);
}

.sess.archived {
  opacity: 0.55;
}

.sess-title {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding-right: 4px;
}

.sess-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 3px;
  font-size: 11px;
  color: var(--dim);
}

/* 操作条在 hover 或选中时出现，避免列表一直挂满图标 */
.sess-acts {
  position: absolute;
  right: 4px;
  top: 4px;
  display: none;
  gap: 0;
  background: var(--panel-2);
  border-radius: 4px;
}

.sess:hover .sess-acts,
.sess.active .sess-acts {
  display: flex;
}

.sess-acts .act {
  padding: 1px 5px;
  min-height: 20px;
  font-size: 11px;
  color: var(--muted);
}

.sess-acts .act:hover {
  color: var(--text);
}

.sess-acts .del:hover {
  color: var(--err);
}

.sess-rename {
  margin-bottom: 2px;
}
</style>
