<template>
  <!--
    旁路问答 (/btw) 的侧边面板。

    为什么是侧边抽屉而不是居中弹窗: 用户往往想「一边看主对话一边问」——
    居中弹窗会盖住主对话, 关掉才能看, 关掉又问不了。抽屉留出主对话。

    为什么不是第三个主区域: btw 是临时性的, 用完就该消失。做成常驻布局
    会让它看起来像正式功能, 用户会以为对话存下来了。

    用 el-drawer 替掉自绘遮罩后，**删掉了约 40 行手工逻辑**：
    Esc 关闭、打开时焦点、点遮罩关闭、连开时的层级 —— 都是它的内置行为。
    以前还要为「初始就 visible=true 时 watch 不触发」补一个 onMounted，
    现在也不需要了。
  -->
  <el-drawer
    :model-value="visible"
    direction="rtl"
    size="440px"
    :with-header="false"
    class="btw-drawer"
    @update:model-value="onDrawerToggle"
  >
    <aside class="btw-panel" role="dialog" aria-label="旁路问答">
      <header class="btw-head">
        <div class="btw-title">
          <span class="btw-badge">btw</span>
          <span class="btw-sub">旁路问答 · 不进入主对话</span>
        </div>
        <div class="btw-acts">
          <el-button
            text
            size="small"
            class="act"
            title="清空这段问答"
            :disabled="!messages.length"
            @click="$emit('clear')"
          >
            清空
          </el-button>
          <el-button text size="small" class="act" title="关闭 (Esc)" @click="$emit('close')">
            ✕
          </el-button>
        </div>
      </header>

      <el-scrollbar ref="listEl" class="btw-body">
        <div v-if="!messages.length" class="btw-empty">
          <div>随口问一句，不打扰主线。</div>
          <div class="btw-hint">这里没有工具，不会读写文件，回答也不进主对话历史。</div>
        </div>

        <template v-for="m in messages" :key="m.id">
          <div v-if="m.role === 'user'" class="btw-msg user">
            <!--
              用户输入**不**走 Markdown。用户写什么就显示什么 —— 他会写
              `ls -la`、`a * b = c` 这类东西，当 Markdown 渲染会变成代码块
              或斜体，看着像自己写错了。主聊天区也是这个规则。
            -->
            <div class="btw-bubble">{{ m.content }}</div>
          </div>
          <div v-else class="btw-msg">
            <!--
              模型回答走 Markdown。与主聊天区一致：代码块、列表、表格
              在旁路问答里同样会用到，不渲染就只是一堆标记符号。
            -->
            <div
              class="btw-bubble md"
              :class="{ streaming: m.streaming }"
              v-html="renderText(m.content)"
            />
          </div>
        </template>

        <div v-for="n in notes" :key="n.id" class="btw-note" :class="{ error: n.error }">
          {{ n.text }}
        </div>
      </el-scrollbar>

      <div class="btw-foot">
        <el-input
          ref="inputEl"
          v-model="draft"
          class="btw-input"
          type="textarea"
          :rows="2"
          resize="none"
          placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"
          :disabled="running"
          @keydown="onKey"
        />
        <el-button
          v-if="running"
          class="btw-send stop"
          type="danger"
          title="停止"
          @click="$emit('abort')"
        >
          ■
        </el-button>
        <el-button
          v-else
          class="btw-send"
          type="primary"
          :disabled="!draft.trim()"
          @click="submit"
        >
          发送
        </el-button>
      </div>
    </aside>
  </el-drawer>
</template>

<script setup>
import { nextTick, ref, watch } from 'vue'
import { renderText, shouldStick } from '../lib/markdown'

const props = defineProps({
  visible: { type: Boolean, default: false },
  messages: { type: Array, default: () => [] },
  notes: { type: Array, default: () => [] },
  running: { type: Boolean, default: false },
})

const emit = defineEmits(['close', 'send', 'abort', 'clear'])

const draft = ref('')
const listEl = ref(null)
const inputEl = ref(null)

/** el-scrollbar 的滚动容器不是根节点，得往里取一层。 */
function scrollEl() {
  return listEl.value?.wrapRef || null
}

/**
 * 只在新内容到来时滚到底，且**仅在用户本来就在底部时**。
 *
 * 用户往上翻看前文时如果还强制滚动，就没法阅读了 —— 这与主聊天区用
 * 同一个 shouldStick 判定。
 */
function scrollToBottom() {
  const el = scrollEl()
  if (el) el.scrollTop = el.scrollHeight
}

watch(
  () => props.messages.map((m) => m.content).join(''),
  async () => {
    const el = scrollEl()
    if (!el) return
    const stick = shouldStick(el, false)
    await nextTick()
    if (stick) scrollToBottom()
  }
)

// 关闭时清掉草稿：不清会让"上次想说的话"在下一次打开时突然出现，
// 像幽灵输入。打开时的聚焦交给 el-drawer（它有 focus 管理）。
watch(
  () => props.visible,
  async (v) => {
    if (v) {
      await nextTick()
      scrollToBottom()
      inputEl.value?.focus?.()
    } else {
      draft.value = ''
    }
  }
)

/**
 * 抽屉自己关了（Esc / 点遮罩 / 关闭按钮）→ 告知父组件。
 *
 * 必须**判断传进来的值**，不能只看 ``visible``。
 *
 * 早先写成 `@update:model-value="visible && $emit('close')"`，当面板
 * 本来就开着时，这句对**任何**事件都成立 —— 包括 `true`。于是父组件
 * 只要重新渲染就可能收到一个莫名其妙的 close，面板直接消失。
 * 测试里那条反向守卫就是为了钉住这个。
 */
function onDrawerToggle(v) {
  if (v === false) emit('close')
}

function submit() {
  const text = draft.value.trim()
  if (!text || props.running) return
  emit('send', text)
  draft.value = ''
}

function onKey(e) {
  // Enter 发送, Shift+Enter 换行 —— 与主输入框一致
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    submit()
  }
}
</script>

<style scoped>
.btw-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.btw-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
  flex: 0 0 auto;
}

.btw-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.btw-badge {
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--bg);
  background: var(--plan);
  padding: 2px 7px;
  border-radius: 4px;
}

.btw-sub {
  font-size: 12px;
  color: var(--muted);
}

.btw-acts {
  margin-left: auto;
  display: flex;
  gap: 4px;
}

/* min-height: 0 是关键：flex 子项默认 min-height:auto，内容多了
   会把容器顶开，滚不动 */
.btw-body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 14px;
}

.btw-empty {
  color: var(--muted);
  font-size: 13px;
  line-height: 1.8;
  padding-top: 20px;
}

.btw-hint {
  color: var(--dim);
  font-size: 12px;
  margin-top: 6px;
}

.btw-msg {
  margin-bottom: 12px;
  display: flex;
}

.btw-msg.user {
  justify-content: flex-end;
}

.btw-bubble {
  max-width: 92%;
  padding: 9px 12px;
  border-radius: 8px;
  background: var(--panel-2);
  border: 1px solid var(--border);
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

/* 用户气泡。
 *
 * 曾经写的是 `background: var(--el-color-primary-light-9)`，指望文字用
 * 默认的 var(--text)。但实际渲染出来的文字颜色是 var(--on-accent)
 * （深色主题下 #0b1220），与淡蓝色底的对比度只有 **1.12** —— 几乎
 * 看不见。用户只能看到一片铁青的方块。
 *
 * 现在两件都写死：背景用 --user-bubble（主题里定义好的一层淡蓝），
 * 文字显式用 --text，不依赖任何继承。
 *
 * 边框用 --accent 而不是纯色，是因为气泡在深色主题下需要一道亮边
 * 才能和面板分开。
 */
.btw-msg.user .btw-bubble {
  background: var(--user-bubble);
  color: var(--text);
  border-color: var(--user-bubble-border);
}

.btw-bubble.streaming::after {
  content: '▊';
  margin-left: 2px;
  animation: btw-blink 1s steps(2) infinite;
}

@keyframes btw-blink {
  50% {
    opacity: 0;
  }
}

.btw-note {
  font-size: 12px;
  color: var(--muted);
  padding: 6px 10px;
  border-left: 2px solid var(--border);
  margin-bottom: 8px;
  white-space: pre-wrap;
}

.btw-note.error {
  color: var(--err);
  border-left-color: var(--err);
}

/*
 * 输入区用 grid 而不是 flex。
 *
 * flex + align-items: stretch 看起来够用，但 el-input 的包装层自带
 * 高度、按钮也自带 margin，两者算出的大小不一致 —— 实测顶端对齐了、
 * 底部还差 14px。
 *
 * grid 的隐式行会把两个格子拉到同一高度，不依赖任何一边的声明。
 */
.btw-foot {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 8px;
  align-items: stretch;
  padding: 12px 14px;
  border-top: 1px solid var(--border);
  flex: 0 0 auto;
}

.btw-input {
  min-width: 0;
}

/*
 * textarea 撑满整个格子的高度。行高写死，避免不同字号下的抖动。
 */
.btw-input :deep(.el-textarea__inner) {
  height: 100%;
  min-height: 56px;
  resize: none;
  font-family: inherit;
  font-size: 13px;
  line-height: 1.6;
}

/*
 * 按钮必须显式撑满格子高度。
 *
 * grid 的 align-items: stretch 期望子项自己没写高度；但 el-button 的
 * 内部 <button> 带了自己的 height，外层 .btw-send 是个 div 包着它，
 * 光靠 stretch 传不下去。写 height: 100% 让外层跟格子同高，再让里层
 * 的 button 也撑满。
 *
 * margin: 0 是因为 Element 会给相邻按钮加 margin-left，那会把它压矮。
 */
.btw-send,
.btw-send :deep(> span),
.btw-foot :deep(.btw-send) {
  height: 100%;
  margin: 0;
}

.btw-send {
  min-width: 64px;
}
</style>
