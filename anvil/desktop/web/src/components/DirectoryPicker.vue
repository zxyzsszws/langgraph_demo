<template>
  <div v-if="visible" class="overlay" @click="$emit('close')">
    <div class="picker" @click.stop>
      <div class="picker-head">
        <span class="title">选择工作区目录</span>
        <span class="spacer" />
        <button class="icon-btn" title="关闭 (Esc)" @click="$emit('close')">✕</button>
      </div>

      <!--
        手输路径是最差的方案: 打错一个字符要等到第一次工具调用才发现,
        而且用户看不出自己错在哪。这里改成浏览 —— 服务端列目录, 点进去。
      -->
      <div class="picker-path">
        <button class="icon-btn" title="上一级" :disabled="!parent" @click="go(parent)">
          ↑
        </button>
        <input :value="path || '（选择磁盘）'" readonly />
      </div>

      <div class="picker-body">
        <div v-if="error" class="picker-error">{{ error }}</div>
        <div v-else-if="loading" class="picker-loading">加载中…</div>
        <template v-else>
          <button
            v-for="e in entries"
            :key="e.path"
            class="picker-row"
            @click="go(e.path)"
          >
            <span class="ico">📁</span>
            <span class="nm">{{ e.name }}</span>
          </button>
          <div v-if="!entries.length" class="picker-loading">没有子目录</div>
        </template>
      </div>

      <div class="picker-foot">
        <span class="cur" :title="path">{{ path || '未选择' }}</span>
        <span class="spacer" />
        <button class="btn-ghost" @click="$emit('close')">取消</button>
        <button class="btn-primary" :disabled="!path" @click="confirm">
          用这个目录
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../lib/api'

const props = defineProps({
  visible: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'pick'])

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

function onKey(e) {
  if (e.key === 'Escape' && props.visible) emit('close')
}

onMounted(() => window.addEventListener('keydown', onKey))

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
onUnmounted(() => window.removeEventListener('keydown', onKey))

defineExpose({ load, reset: () => load('') })
</script>
