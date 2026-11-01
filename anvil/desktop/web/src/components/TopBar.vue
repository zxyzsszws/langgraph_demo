<template>
  <div id="topbar">
    <el-button
      class="icon-btn"
      text
      title="切换侧栏"
      @click="$emit('toggle-sidebar')"
    >
      ☰
    </el-button>

    <span class="tid" :title="threadId">{{ threadId || '—' }}</span>
    <span class="spacer" />

    <!--
      build / plan 用 el-radio-group 而不是两个 el-button：
      它是**单选**语义，radio 自带「只有一个选中」的行为和键盘导航
      （方向键切换），而按钮组得自己维护。

      `data-mode` 保留在 label 上：测试靠它定位具体是哪个模式，
      而 el-radio 的真实 input 是自动生成的，没有稳定的选择器。
    -->
    <el-radio-group
      class="mode-switch"
      :model-value="mode"
      size="small"
      @update:model-value="$emit('set-mode', $event)"
    >
      <el-radio-button value="build" data-mode="build">build</el-radio-button>
      <el-radio-button value="plan" data-mode="plan">plan</el-radio-button>
    </el-radio-group>

    <el-select
      class="model-sel"
      :model-value="model"
      :disabled="!threadId || !models.length"
      placeholder="无可用模型"
      size="small"
      title="切换本会话使用的模型"
      @update:model-value="$emit('set-model', $event)"
    >
      <el-option
        v-for="m in models"
        :key="m.id"
        :label="m.label || m.id"
        :value="m.id"
      />
    </el-select>

    <el-button
      class="icon-btn ctx-btn"
      text
      title="查看当前上下文大小"
      @click="$emit('show-context')"
    >
      上下文
    </el-button>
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

<style scoped>
/*
 * 布局部分留着自己写：这是**页面骨架**，不是通用控件。
 * 让 Element 管按钮长什么样，位置和尺寸仍由这里决定。
 */
#topbar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 12px;
  height: 44px;
  border-bottom: 1px solid var(--border);
  background: var(--panel);
  flex: 0 0 auto;
}

.tid {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--muted);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.spacer {
  flex: 1;
}

.model-sel {
  width: 200px;
}

.icon-btn {
  font-size: 13px;
}
</style>
