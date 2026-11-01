<template>
  <div id="topbar">
    <button class="icon-btn" title="切换侧栏" @click="$emit('toggle-sidebar')">☰</button>
    <span class="tid" :title="threadId">{{ threadId || '—' }}</span>
    <span class="spacer" />

    <div class="mode-switch">
      <button
        :class="{ on: mode === 'build' }"
        data-mode="build"
        @click="$emit('set-mode', 'build')"
      >
        build
      </button>
      <button
        :class="{ on: mode === 'plan' }"
        data-mode="plan"
        @click="$emit('set-mode', 'plan')"
      >
        plan
      </button>
    </div>

    <select
      class="model-sel"
      :value="model"
      :disabled="!threadId || !models.length"
      title="切换本会话使用的模型"
      @change="$emit('set-model', $event.target.value)"
    >
      <option v-if="!models.length" value="">无可用模型</option>
      <option v-for="m in models" :key="m.id" :value="m.id">
        {{ m.label || m.id }}
      </option>
    </select>

    <button class="icon-btn ctx-btn" title="查看当前上下文大小" @click="$emit('show-context')">
      上下文
    </button>
  </div>
</template>

<script setup>
defineProps({
  threadId: { type: String, default: '' },
  mode: { type: String, default: 'build' },
  model: { type: String, default: '' },
  models: { type: Array, default: () => [] },
})
defineEmits(['toggle-sidebar', 'set-mode', 'set-model', 'show-context'])
</script>
