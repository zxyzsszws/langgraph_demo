<template>
  <!--
    子代理面板 —— 单独展示子代理的对话。

    为什么要有这个面板
    ==================

    父会话里只看到子代理的**最终报告** (一段文本)。子代理到底怎么想的、
    调了什么工具、中间改了主意没有 —— 全都看不到。

    这不是「锦上添花」: 子代理是**独立上下文**的, 它的推理过程对父会话
    是不可见的。用户想核对「这个结论是怎么来的」时, 主对话里查不到。

    为什么不直接塞进主对话
    ======================

    子代理的中间过程可能很长 (几十条工具调用)。塞进主对话会:
    - 撑爆主对话的阅读体验
    - 让「谁在说话」变得混乱 —— 子代理的话不是父 agent 说的话

    所以做成**独立面板**, 像 btw 面板那样从右侧抽屉出来。

    为什么用抽屉而不是第三个主区域
    ==============================

    同 btw: 子代理是**某次派发**的产物, 看完就该收起。做成常驻区域会
    让人以为它是主界面的一部分。
  -->
  <!--
    ``resizable`` —— Element 自带的拖动条（跟 btw 面板同一套）。

    宽度存成 CSS 变量 ``--sub-panel-width``，抽屉的 size 读它，
    所以重新打开时还是上次那个宽度。
  -->
  <el-drawer
    :model-value="visible"
    direction="rtl"
    :size="'var(--sub-panel-width, 520px)'"
    resizable
    :with-header="false"
    class="sub-drawer"
    @update:model-value="onDrawerToggle"
    @resize="onResize"
    @resize-end="onResizeEnd"
  >
    <aside class="sub-panel" role="dialog" aria-label="子代理">
      <header class="sub-head">
        <div class="sub-title">
          <span class="sub-badge">subagent</span>
          <span class="sub-sub">子代理对话 · 独立上下文</span>
        </div>
        <div class="sub-acts">
          <el-button text size="small" class="act" title="刷新" @click="$emit('refresh')">
            刷新
          </el-button>
          <el-button text size="small" class="act" title="关闭 (Esc)" @click="$emit('close')">
            ✕
          </el-button>
        </div>
      </header>

      <el-scrollbar ref="listEl" class="sub-body">
        <div v-if="!runs.length" class="sub-empty">
          <div>这个会话还没有派过子代理。</div>
          <div class="sub-hint">
            父 agent 调用 <code>subagent</code> 工具后, 这里会列出每次派发。
          </div>
        </div>

        <template v-for="r in runs" :key="r.run_id">
          <div class="sub-run" :class="{ active: expandedId === r.run_id }">
            <button class="sub-run-head" type="button" @click="toggle(r.run_id)">
              <span class="sub-run-name">{{ r.agent || 'subagent' }}</span>
              <span class="sub-run-status" :class="statusClass(r)">{{ statusText(r) }}</span>
              <span class="sub-run-caret">{{ expandedId === r.run_id ? '▾' : '▸' }}</span>
            </button>

            <div v-if="expandedId === r.run_id" class="sub-run-detail">
              <!--
                子代理的**最终回答**。它来自子代理线程的最后一条模型输出,
                不在父会话里 —— 父会话只拿到工具返回值 (一段摘要)。
              -->
              <div v-if="r.summary" class="sub-summary" v-text="r.summary" />

              <!--
                完整对话。点开才加载 —— 一次拉全部子代理的对话可能很大。
              -->
              <div v-if="loadingId === r.run_id" class="sub-loading">加载中…</div>
              <template v-else-if="detailId === r.run_id">
                <div v-if="!detail.length" class="sub-hint">这个子代理没有留下对话记录。</div>
                <template v-for="m in detail" :key="m.id">
                  <div v-if="m.role === 'user'" class="sub-msg user">
                    <div class="sub-bubble plain">{{ m.content }}</div>
                  </div>
                  <div v-else-if="m.type === 'tool_call'" class="sub-tool">
                    <span class="sub-tool-name">{{ m.tool?.name || 'tool' }}</span>
                    <span class="sub-tool-args">{{ argsText(m) }}</span>
                  </div>
                  <div v-else-if="m.type === 'tool_result'" class="sub-tool-result">
                    <span class="sub-tool-name">{{ m.result?.name || 'result' }}</span>
                    <span class="sub-tool-args">{{ (m.content || '').slice(0, 400) }}</span>
                  </div>
                  <div v-else class="sub-msg">
                    <div
                      class="sub-bubble md"
                      v-html="renderText(m.content)"
                    />
                  </div>
                </template>
              </template>
              <el-button
                v-if="detailId !== r.run_id"
                size="small"
                text
                class="sub-load"
                @click="$emit('load', r.run_id)"
              >
                查看完整对话
              </el-button>
            </div>
          </div>
        </template>
      </el-scrollbar>
    </aside>
  </el-drawer>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { renderText } from '../lib/markdown'
import {
  clampPanelWidth,
  maxPanelWidth,
  readPanelWidth,
  savePanelWidth,
} from '../lib/panelWidth'

const props = defineProps({
  visible: { type: Boolean, default: false },
  runs: { type: Array, default: () => [] },
  detail: { type: Array, default: () => [] },
  detailId: { type: String, default: '' },
  loadingId: { type: String, default: '' },
})

const emit = defineEmits(['close', 'refresh', 'load'])

const listEl = ref(null)

/**
 * 面板宽度（跟 btw 面板同一套逻辑）。
 *
 * 存在 localStorage 里，每次打开抽屉时恢复。Element 的 resizable
 * 只管「这一次的拖动」，不管「下次打开还是这个宽」。
 *
 * 宽度同时写进 CSS 变量 ``--sub-panel-width`` —— 抽屉的 size 属性
 * 读的就是它，所以重新打开时 Element 会自动用这个宽度。
 */
const PANEL_WIDTH_KEY = 'subagent'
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
  document.documentElement.style.setProperty('--sub-panel-width', `${v}px`)
}

/** 拖动中 —— 只更新显示，不写盘（每帧写盘是几十次 IO）。 */
function onResize(_evt, size) {
  // 写 CSS 变量而不是直接改 DOM：CSS 里有
  // `width: var(--sub-panel-width) !important`，变量才是唯一真值。
  // 直接改行内样式的话，Vue 下一次渲染会用 Element 算出的值
  // （没夹过边界的）盖回去。
  const v = clampPanelWidth(
    Math.min(size, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  if (typeof document !== 'undefined') {
    document.documentElement.style.setProperty('--sub-panel-width', `${v}px`)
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
    document.documentElement.style.setProperty('--sub-panel-width', `${v}px`)
  }
  savePanelWidth(PANEL_WIDTH_KEY, v)
}

// 视口变窄时把宽度收回来。
//
// 不收的话：用户拖到 700px, 然后把窗口缩到 900px —— 面板还是 700px,
// 主区只剩 200px, 完全没法用。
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
 * 当前展开的 run。
 *
 * 空串 = **跟随默认**（展开第一个）。这样面板刚打开时能直接看到东西,
 * 而不用依赖 watcher 在 mount 时触发 —— ``watch`` 不带 ``immediate``
 * 不会在初始值上跑, 那样展开区就永远是空的。
 */
const activeId = ref('')

/** 实际展开的 run_id: 用户选了就用用户的, 没选就用第一个。 */
const expandedId = computed(() => {
  if (activeId.value) return activeId.value
  return props.runs.length ? props.runs[0].run_id : ''
})

/** el-scrollbar 的滚动容器不是根节点, 得往里取一层。 */
function scrollEl() {
  return listEl.value?.wrapRef || null
}

function scrollToBottom() {
  const el = scrollEl()
  if (el) el.scrollTop = el.scrollHeight
}

/**
 * 状态文案。
 *
 * 子代理的 verdict 有四种 (ok / partial / blocked / error), 全是**英文**
 * —— 它们是子代理自己的判断, 翻译了会丢掉精确性。但 UI 里给个中文说明
 * 更友好, 所以两边都有: 英文是原值, 中文是解释。
 *
 * `running` 是**本地**状态 (子代理还在跑), 不是子代理的 verdict ——
 * 所以它没有对应的英文原值, 不加后缀。
 */
const STATUS_TEXT = {
  ok: { label: '完成', cls: 'ok' },
  partial: { label: '部分完成', cls: 'warn' },
  blocked: { label: '被阻止', cls: 'warn' },
  error: { label: '出错', cls: 'bad' },
  running: { label: '运行中', cls: 'run' },
}

function statusInfo(r) {
  const key = (r?.status || '').toLowerCase()
  if (STATUS_TEXT[key]) return STATUS_TEXT[key]
  // 没有状态 (老版本 / 兜底扫描出来的): 不编一个状态出来
  return { label: '已完成', cls: 'ok' }
}

function statusText(r) {
  const info = statusInfo(r)
  const raw = (r?.status || '').toLowerCase()
  // 英文原值已经和中文标签说的是一回事时, 不重复显示
  if (!raw || raw === 'running' || raw === info.label.toLowerCase()) {
    return info.label
  }
  return `${info.label} · ${r.status}`
}

function statusClass(r) {
  return statusInfo(r).cls
}

/**
 * 工具调用的参数摘要。
 *
 * 只显示**有意义**的那个参数 —— 跟主对话的 ToolCard 同一套规则:
 * 命令、路径、检索式。显示整个 JSON 只会占地方。
 */
function argsText(m) {
  const args = m?.tool?.args || {}
  const name = m?.tool?.name || ''
  if (name === 'bash' && args.command) return args.command
  if (['read', 'write', 'edit'].includes(name) && args.path) return args.path
  if (name === 'web_search' && args.query) return args.query
  if (name === 'fetch_url' && args.url) return args.url
  return Object.entries(args)
    .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
    .join(' ')
}

function toggle(runId) {
  activeId.value = expandedId.value === runId ? '' : runId
}

function onDrawerToggle(v) {
  if (v === false) emit('close')
}

// 打开时自动展开第一个 —— 用户点开面板就是想看东西。
watch(
  () => props.visible,
  async (v) => {
    if (v) {
      await nextTick()
      scrollToBottom()
    }
  }
)

/*
  换会话后重置展开状态。

  只在**用户选的 run 消失了**时才清 —— 否则每次刷新列表 (派发新子
  代理后会自动刷) 都会把用户展开的第 2 个折叠回第 1 个, 很烦。
*/
watch(
  () => props.runs,
  (runs) => {
    if (activeId.value && !runs.some((r) => r.run_id === activeId.value)) {
      activeId.value = ''
    }
  }
)
</script>

<style scoped>
.sub-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.sub-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
  flex: 0 0 auto;
}

.sub-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sub-badge {
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--bg);
  background: var(--accent);
  padding: 2px 7px;
  border-radius: 4px;
}

.sub-sub {
  font-size: 12px;
  color: var(--muted);
}

.sub-acts {
  margin-left: auto;
  display: flex;
  gap: 4px;
}

/* min-height: 0 是关键: flex 子项默认 min-height:auto, 内容多了
   会把容器顶开, 滚不动 */
.sub-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 14px;
}

.sub-empty {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.8;
  padding-top: 20px;
}

.sub-hint {
  color: var(--dim);
  font-size: 12px;
  margin-top: 6px;
}

.sub-run {
  border: 1px solid var(--border);
  border-radius: 8px;
  margin-bottom: 10px;
  overflow: hidden;
}

.sub-run.active {
  border-color: var(--accent);
}

.sub-run-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 9px 12px;
  background: var(--panel-2);
  border: 0;
  cursor: pointer;
  text-align: left;
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.sub-run-head:hover {
  background: var(--panel-3);
}

.sub-run-name {
  font-family: var(--mono);
  font-weight: 600;
}

.sub-run-status {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--border);
  color: var(--muted);
}

.sub-run-status.ok {
  color: var(--ok);
  border-color: var(--ok);
}

.sub-run-status.warn {
  color: var(--warn);
  border-color: var(--warn);
}

.sub-run-status.bad {
  color: var(--err);
  border-color: var(--err);
}

/* 运行中 —— 还在跑, 不是 verdict。 */
.sub-run-status.run {
  color: var(--accent);
  border-color: var(--accent);
}

.sub-run-caret {
  margin-left: auto;
  color: var(--dim);
  font-size: 11px;
}

.sub-run-detail {
  padding: 10px 12px;
}

/*
 * 子代理的最终回答。
 *
 * 用 plain + pre-wrap 而不是 Markdown —— 它是**报告**, 可能带
 * "STATUS: ok" 这类结构化前缀, 渲染成标题反而怪。
 */
.sub-summary {
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--panel-2);
  border-left: 2px solid var(--accent);
  padding: 8px 10px;
  border-radius: 0 6px 6px 0;
  margin-bottom: 10px;
  max-height: 220px;
  overflow-y: auto;
}

.sub-msg {
  margin-bottom: 10px;
  display: flex;
}

.sub-msg.user {
  justify-content: flex-end;
}

.sub-bubble {
  max-width: 92%;
  padding: 8px 11px;
  border-radius: 8px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  font-size: 13px;
  line-height: 1.7;
  word-break: break-word;
}

/*
  只有**纯文本**气泡才 pre-wrap。

  Markdown 气泡不能加: 渲染出来的是块级元素 (``<p>``), pre-wrap 会
  把 HTML 源码里的换行当成真换行显示 —— 一句 "Let me add them up."
  会显示成三行 (多两个空行), 气泡高度凭空多 22px。

  主对话的 ``.text.md`` 就是这么分的: ``.text.plain`` 有 pre-wrap,
  ``.text.md`` 没有。这里跟着同一套规则。
*/
.sub-bubble.plain {
  white-space: pre-wrap;
}

/* Markdown 块级元素的间距 —— 跟主对话的 .md 同一套。 */
.sub-bubble.md > :first-child { margin-top: 0; }
.sub-bubble.md > :last-child { margin-bottom: 0; }
.sub-bubble.md p { margin: 0; }
.sub-bubble.md ul,
.sub-bubble.md ol { margin: 6px 0; padding-left: 20px; }
.sub-bubble.md li { margin: 2px 0; }
.sub-bubble.md code {
  background: var(--panel-3);
  padding: 1px 4px;
  border-radius: 3px;
  font-family: ui-monospace, Consolas, monospace;
  font-size: 12px;
}
.sub-bubble.md pre {
  background: var(--panel-3);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 9px 11px;
  overflow-x: auto;
  margin: 6px 0;
}
.sub-bubble.md pre code { background: none; padding: 0; }

.sub-msg.user .sub-bubble {
  background: var(--user-bubble);
  color: var(--text);
  border-color: var(--user-bubble-border);
}

.sub-tool {
  display: flex;
  gap: 8px;
  align-items: baseline;
  font-family: var(--mono);
  font-size: 11px;
  padding: 4px 8px;
  margin-bottom: 6px;
  border-left: 2px solid var(--border);
  color: var(--muted);
}

.sub-tool-name {
  font-weight: 700;
  color: var(--accent);
}

.sub-tool-args {
  white-space: pre-wrap;
  word-break: break-all;
  opacity: 0.85;
}

/* 工具结果 —— 永远 plain text, 不做 Markdown 渲染。 */
.sub-tool-result {
  display: flex;
  gap: 8px;
  align-items: baseline;
  font-family: var(--mono);
  font-size: 11px;
  padding: 4px 8px;
  margin-bottom: 6px;
  border-left: 2px solid var(--ok);
  color: var(--muted);
}

.sub-loading {
  font-size: 12px;
  color: var(--muted);
  padding: 8px 0;
}

.sub-load {
  font-size: 12px;
}
</style>
