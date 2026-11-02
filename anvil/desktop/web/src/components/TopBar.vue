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

    <!--
      主题选择器。

      用 el-dropdown 而不是 el-select：主题是"一次性选一个"的设置，
      而不是表单字段；下拉菜单可以顺便显示每个主题的说明（hint），
      select 的 option 放不下两行。

      `data-theme-opt` 给测试定位用 —— el-dropdown-item 渲染出来的
      结构由 Element 控制，没有稳定的选择器。
    -->
    <el-dropdown trigger="click" class="theme-sel" @command="$emit('set-theme', $event)">
      <el-button class="icon-btn theme-btn" text title="切换主题">
        {{ currentLabel }}
      </el-button>
      <template #dropdown>
        <el-dropdown-menu>
          <el-dropdown-item
            v-for="t in themes"
            :key="t.id"
            :command="t.id"
            :data-theme-opt="t.id"
            :class="['theme-item', { on: t.id === theme }]"
          >
            <span class="theme-name">{{ t.label }}</span>
            <span class="theme-hint">{{ t.hint }}</span>
          </el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  threadId: { type: String, default: '' },
  mode: { type: String, default: 'build' },
  model: { type: String, default: '' },
  models: { type: Array, default: () => [] },
  theme: { type: String, default: 'dark' },
  themes: { type: Array, default: () => [] },
})
const emit = defineEmits(['toggle-sidebar', 'set-mode', 'set-model', 'show-context', 'set-theme'])

/** 当前主题的中文名。找不到时退回 id，至少不会显示空白。 */
const currentLabel = computed(() => {
  const hit = props.themes.find((t) => t.id === props.theme)
  return hit ? hit.label : props.theme
})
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

/*
 * 主题菜单项。
 *
 * 两行：主题名 + 一句话说明。只写名字（深色/浅色/暖色）用户不知道
 * 差别在哪，尤其"暖色"和"深色"哪个不刺眼，得试过才知道。
 */
.theme-item {
  display: flex !important;
  flex-direction: column;
  align-items: flex-start;
  line-height: 1.35;
  padding: 6px 14px !important;
}
.theme-name {
  font-size: 13px;
}
.theme-hint {
  font-size: 11px;
  color: var(--dim);
}
/* 当前主题打勾 */
.theme-item.on .theme-name::after {
  content: ' ✓';
  color: var(--accent);
}
.theme-item.on .theme-name {
  color: var(--accent);
}
</style>
