<template>
  <!--
    用 el-dialog 替掉自绘遮罩。它自带 Esc 关闭、焦点锁定、滚动锁定，
    所以原来那两个 keydown 监听可以去掉。

    `:model-value` + `@update:model-value` 而不是 v-model：关闭要往外
    发 close 事件，让父组件拥有"是否可见"这个状态（单向数据流）。
  -->
  <el-dialog
    :model-value="visible"
    title="选择工作区目录"
    width="560px"
    class="picker-dialog"
    @update:model-value="onDialogToggle"
  >
    <!--
      手输路径是最差的方案: 打错一个字符要等到第一次工具调用才发现,
      而且用户看不出自己错在哪。这里改成浏览 —— 服务端列目录, 点进去。
    -->
    <div class="picker-path">
      <el-button
        text
        class="icon-btn"
        title="上一级"
        :disabled="!parent"
        @click="go(parent)"
      >
        ↑
      </el-button>
      <el-input :model-value="path || '（选择磁盘）'" readonly size="small" />
    </div>

    <el-scrollbar class="picker-body">
      <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />

      <div v-else-if="loading" class="picker-hint">
        <el-icon class="is-loading"><Loading /></el-icon>
        加载中…
      </div>

      <template v-else>
        <div
          v-for="e in entries"
          :key="e.path"
          class="picker-row"
          role="button"
          tabindex="0"
          @click="go(e.path)"
          @keydown.enter="go(e.path)"
        >
          <span class="ico">📁</span>
          <span class="nm">{{ e.name }}</span>
        </div>
        <div v-if="!entries.length" class="picker-hint">没有子目录</div>
      </template>
    </el-scrollbar>

    <template #footer>
      <div class="picker-foot">
        <span class="cur" :title="path">{{ path || '未选择' }}</span>
        <span class="spacer" />
        <el-button @click="$emit('close')">取消</el-button>
        <el-button type="primary" :disabled="!path" @click="confirm">
          用这个目录
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { ref, watch } from 'vue'
import { Loading } from '@element-plus/icons-vue'
import { api } from '../lib/api'

const props = defineProps({
  visible: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'pick'])

/** 对话框自己关了 → 告知父组件。同样要判断值，理由同 BtwPanel。 */
function onDialogToggle(v) {
  if (v === false) emit('close')
}

const path = ref('')
const parent = ref(null)
const entries = ref([])
const loading = ref(false)
const error = ref('')

async function load(target) {
  loading.value = true
  error.value = ''
  try {
    const q = target ? `?path=${encodeURIComponent(target)}` : ''
    const d = await api.get(`/api/workspaces/browse${q}`)
    path.value = d.path || ''
    parent.value = d.parent
    entries.value = d.entries || []
  } catch (e) {
    error.value = e.message
    entries.value = []
  } finally {
    loading.value = false
  }
}

function go(target) {
  if (target) load(target)
}

function confirm() {
  if (!path.value) return
  emit('pick', path.value)
  emit('close')
}

/**
 * Load on open, not on mount.
 *
 * The component is mounted once and only toggles `visible`, so an
 * ``onMounted``-only fetch ran while it was still hidden -- and once you
 * closed and reopened it, the old listing came back instead of a fresh one
 * (the directory may have changed in between).
 */
watch(
  () => props.visible,
  (v) => {
    if (v) load(path.value || '')
  },
  { immediate: true }
)

defineExpose({ load, reset: () => load('') })
</script>

<style scoped>
.picker-path {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 10px;
}

.picker-body {
  height: 320px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel-2);
  padding: 4px;
}

.picker-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 4px;
  cursor: pointer;
  font-size: 13px;
}

.picker-row:hover,
.picker-row:focus {
  background: var(--panel-3);
  outline: none;
}

.picker-row .ico {
  font-size: 13px;
}

.picker-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 13px;
  padding: 12px;
}

.picker-foot {
  display: flex;
  align-items: center;
  gap: 8px;
}

.picker-foot .cur {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--dim);
  max-width: 300px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  direction: rtl;
  text-align: left;
}

.picker-foot .spacer {
  flex: 1;
}
</style>
