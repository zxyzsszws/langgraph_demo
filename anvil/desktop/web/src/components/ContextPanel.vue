<template>
  <!--
    用 el-drawer 代替自绘遮罩 + 定位面板。
    它自带遮罩、Esc 关闭、焦点锁定、滚动锁定、层级管理 —— 这些以前
    都得自己写，而且边界情况（连开两个面板、打开时滚动）容易出错。

    `v-model` 绑 visible：关掉时 Element 会 emit update:modelValue，
    这里翻译成原有的 close 事件，父组件不用改。
  -->
  <!--
    ``resizable`` —— Element 自带的拖动条（跟 btw / 子代理面板同一套）。

    上下文面板默认 520px，但 debug 模式下的 system prompt 全文可能
    很长 —— 窄面板里看 system prompt 是一件痛苦的事。

    宽度存成 CSS 变量 ``--ctx-panel-width``，抽屉的 size 读它，
    所以重新打开时还是上次那个宽度。
  -->
  <el-drawer
    :model-value="visible"
    direction="rtl"
    :size="'var(--ctx-panel-width, 520px)'"
    resizable
    :with-header="false"
    class="ctx-drawer"
    @update:model-value="onDrawerToggle"
    @resize="onResize"
    @resize-end="onResizeEnd"
  >
    <div class="ctx-panel">
      <div class="ctx-head">
        <span class="title">上下文</span>
        <el-checkbox
          :model-value="debug"
          size="small"
          title="拉取 system prompt 全文与最近消息（内容较多）"
          @update:model-value="$emit('update:debug', $event)"
        >
          debug
        </el-checkbox>
        <span class="spacer" />
        <el-button text class="icon-btn ctx-close" title="关闭 (Esc)" @click="$emit('close')">
          ✕
        </el-button>
      </div>

      <div class="ctx-stats">
        <template v-if="data">
          <div class="stat total">
            <div class="k">total</div>
            <div class="v">~{{ fmt(data.total_tokens) }}</div>
            <div class="sub">tokens</div>
          </div>
          <div class="stat">
            <div class="k">system</div>
            <div class="v">~{{ fmt(data.system_tokens) }}</div>
            <div class="sub">{{ fmt(data.system_chars) }} 字符</div>
          </div>
          <div class="stat">
            <div class="k">tools</div>
            <div class="v">~{{ fmt(data.tools_tokens) }}</div>
            <div class="sub">schemas</div>
          </div>
          <div class="stat">
            <div class="k">messages</div>
            <div class="v">~{{ fmt(data.messages_tokens) }}</div>
            <div class="sub">{{ data.message_count }} 条</div>
          </div>
          <div class="stat">
            <div class="k">mode</div>
            <div class="v">{{ data.mode }}</div>
            <div class="sub">{{ data.model }}</div>
          </div>
        </template>
        <div v-else class="ctx-note">{{ error || '读取中…' }}</div>
      </div>

      <el-scrollbar class="ctx-body">
        <template v-if="data">
          <template v-if="!debug">
            <div class="ctx-note">
              勾选上方的 <b>debug</b> 可展开 system prompt 全文与最近
              {{ msgLimit }} 条消息。
              <br />
              token 为本地估算（tiktoken <code>cl100k_base</code>），与实际计费存在偏差，只看量级即可。
            </div>
          </template>

          <template v-else>
            <section v-if="sectionRows.length">
              <h4>system prompt 分段</h4>
              <pre class="ctx-pre"><div v-for="[k, v] in sectionRows" :key="k">{{ k }}: <b>{{ v }}</b> 字符</div></pre>
            </section>

            <section v-if="data.tools && data.tools.length">
              <h4>工具（声明顺序）</h4>
              <pre class="ctx-pre">{{ data.tools.join(' → ') }}</pre>
            </section>

            <section v-if="data.system_prompt">
              <h4>
                system prompt
                <span class="cnt">{{ data.system_prompt.length }} 字符</span>
              </h4>
              <pre class="ctx-pre ctx-prompt">{{ data.system_prompt }}</pre>
            </section>

            <section>
              <h4 v-if="data.messages && data.messages.length">
                最近消息
                <span class="cnt">{{ data.messages.length }} / {{ data.message_count }}</span>
              </h4>
              <h4 v-else>最近消息</h4>

              <div v-if="!data.messages || !data.messages.length" class="ctx-note">
                这个会话还没有消息。
              </div>
              <div v-for="m in data.messages" :key="m.index" class="ctx-msg">
                <div class="mh">
                  <span class="role" :class="m.role">{{ m.role }}</span>
                  <span v-if="m.name" class="meta">{{ m.name }}</span>
                  <span class="spacer" />
                  <span class="meta">
                    #{{ m.index }} · {{ m.chars }} 字符 · ~{{ m.tokens }} tok
                  </span>
                </div>
                <div class="mbody">{{ m.content }}</div>
              </div>
            </section>
          </template>
        </template>
      </el-scrollbar>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import {
  clampPanelWidth,
  maxPanelWidth,
  readPanelWidth,
  savePanelWidth,
} from '../lib/panelWidth'

const props = defineProps({
  visible: { type: Boolean, default: false },
  data: { type: Object, default: null },
  error: { type: String, default: '' },
  debug: { type: Boolean, default: false },
  msgLimit: { type: Number, default: 8 },
})
const emit = defineEmits(['close', 'update:debug'])

/**
 * 面板宽度（跟 btw / 子代理面板同一套逻辑）。
 *
 * 存在 localStorage 里，每次打开抽屉时恢复。Element 的 resizable
 * 只管「这一次的拖动」，不管「下次打开还是这个宽」。
 *
 * 宽度同时写进 CSS 变量 ``--ctx-panel-width`` —— 抽屉的 size 属性
 * 读的就是它，所以重新打开时 Element 会自动用这个宽度。
 */
const PANEL_WIDTH_KEY = 'context'
const PANEL_WIDTH_DEFAULT = 520
const panelWidth = ref(readPanelWidth(PANEL_WIDTH_KEY, PANEL_WIDTH_DEFAULT))

/** 把宽度写进 CSS 变量 —— 抽屉的 size 读它。 */
function applyPanelWidth() {
  if (typeof document === 'undefined') return
  const v = clampPanelWidth(
    Math.min(panelWidth.value, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  document.documentElement.style.setProperty('--ctx-panel-width', `${v}px`)
}

/** 拖动中 —— 只更新显示，不写盘（每帧写盘是几十次 IO）。 */
function onResize(_evt, size) {
  // 写 CSS 变量而不是直接改 DOM：CSS 里有
  // `width: var(--ctx-panel-width) !important`，变量才是唯一真值。
  // 直接改行内样式的话，Vue 下一次渲染会用 Element 算出的值
  // （没夹过边界的）盖回去。
  const v = clampPanelWidth(
    Math.min(size, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  if (typeof document !== 'undefined') {
    document.documentElement.style.setProperty('--ctx-panel-width', `${v}px`)
  }
}

/** 松手 —— 写盘。写的是夹过的值。 */
function onResizeEnd(_evt, size) {
  const v = clampPanelWidth(
    Math.min(size, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  if (typeof document !== 'undefined') {
    document.documentElement.style.setProperty('--ctx-panel-width', `${v}px`)
  }
  savePanelWidth(PANEL_WIDTH_KEY, v)
}

// 视口变窄时把宽度收回来。
watch(
  () => (typeof window !== 'undefined' ? window.innerWidth : 0),
  (vw) => {
    const capped = clampPanelWidth(
      Math.min(panelWidth.value, maxPanelWidth(vw)),
      PANEL_WIDTH_DEFAULT
    )
    if (capped !== panelWidth.value) {
      panelWidth.value = capped
      applyPanelWidth()
    }
  }
)

// 抽屉打开时把存好的宽度应用上去。
watch(
  () => props.visible,
  async (v) => {
    if (v) {
      await nextTick()
      applyPanelWidth()
    }
  }
)

/**
 * 抽屉自己关了 → 告知父组件。
 *
 * 必须判断传进来的值。写成 `visible && $emit('close')` 的话，面板开着时
 * 对 `true` 也会发 close —— 父组件任何一次重渲染都可能把面板关掉。
 */
function onDrawerToggle(v) {
  if (v === false) emit('close')
}

const fmt = (n) => (n || 0).toLocaleString()

const sectionRows = computed(() =>
  Object.entries(props.data?.system_sections || {})
)
</script>

<style scoped>
/* 抽屉内部是纵向三段：头 / 统计条 / 可滚动正文 */
.ctx-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.ctx-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  flex: 0 0 auto;
}

.ctx-head .title {
  font-weight: 600;
}

.spacer {
  flex: 1;
}

.ctx-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
  flex: 0 0 auto;
}

.stat {
  flex: 1 1 90px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 8px 10px;
}

.stat.total {
  border-color: var(--accent);
}

.stat .k {
  font-size: 11px;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.stat .v {
  font-size: 16px;
  font-weight: 600;
  font-family: var(--mono);
}

.stat .sub {
  font-size: 11px;
  color: var(--dim);
}

/* 关键：可滚动区域必须有 min-height: 0，否则在 flex 容器里
   会被内容撑开，滚不动 */
.ctx-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 12px 16px 24px;
}

.ctx-note {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.ctx-body section {
  margin-bottom: 18px;
}

.ctx-body h4 {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.05em;
  display: flex;
  align-items: center;
  gap: 8px;
}

.ctx-body h4 .cnt {
  color: var(--dim);
  text-transform: none;
  letter-spacing: 0;
  font-weight: 400;
}

.ctx-pre {
  margin: 0;
  padding: 10px 12px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  border-radius: 6px;
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 320px;
  overflow: auto;
}

.ctx-prompt {
  max-height: 420px;
}

.ctx-msg {
  border: 1px solid var(--border);
  border-radius: 6px;
  margin-bottom: 8px;
  overflow: hidden;
}

.ctx-msg .mh {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  background: var(--panel-2);
  font-size: 11px;
}

.ctx-msg .role {
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.ctx-msg .role.user {
  color: var(--accent);
}
.ctx-msg .role.assistant {
  color: var(--ok);
}
.ctx-msg .role.tool {
  color: var(--tool);
}

.ctx-msg .mh .spacer {
  flex: 1;
}

.ctx-msg .meta {
  color: var(--dim);
}

.ctx-msg .mbody {
  padding: 8px 10px;
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 200px;
  overflow: auto;
}
</style>
