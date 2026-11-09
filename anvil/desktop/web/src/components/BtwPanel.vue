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
  <!--
    ``resizable`` —— Element 自带的拖动条。

    不用自己写拖动条：Element 的 ``useResizable`` 已经处理好了
    RTL 方向的定位（``.el-drawer.rtl > .el-drawer__dragger`` 是
    ``left: 0``），拖左变宽、拖右变窄，方向是对的。

    自己写要处理的东西：拖动条的定位（el-drawer 没有这个插槽）、
    拖动时选中文字、跨过 4px 这种离谱边界、还有松手后的持久化。

    ``size`` 写成 ``var(--btw-panel-width, 440px)``：宽度存成 CSS
    变量，重新打开时直接就是上次那个宽度。
  -->
  <el-drawer
    :model-value="visible"
    direction="rtl"
    :size="'var(--btw-panel-width, 440px)'"
    resizable
    :with-header="false"
    class="btw-drawer"
    @update:model-value="onDrawerToggle"
    @resize="onResize"
    @resize-end="onResizeEnd"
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
        <!--
          结构跟主会话的 .input-wrap 一致：一个带边框的容器，
          左边输入框、右边发送按钮。两个面板并排时是同一套控件。
        -->
        <div class="btw-input-wrap">
          <!--
            原生 textarea，不是 el-input。

            原因跟主会话的 Composer 完全一样（见 Composer.vue 的注释）：
            Element 的 el-input type="textarea" 会包一层内部容器，并把
            算出来的高度写在**行内样式**上；而它的 autosize 是拿
            **placeholder** 去量的 —— 这里的 placeholder
            「问点什么…（Enter 发送，Shift+Enter 换行）」在窄面板里会
            折成两行，于是输入框天生就比一行高。

            实测：换成 el-input 后最小高度 47px，而主会话是 26px。

            原生 textarea 没有这个问题：高度完全由我们的 autoSize()
            决定，输入框跟主会话**逐像素**一致。
          -->
          <textarea
            ref="inputEl"
            v-model="draft"
            class="btw-input"
            rows="1"
            :placeholder="running ? '执行中…' : '问点什么…'"
            :disabled="running"
            @keydown="onKey"
            @input="autoSize"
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
        <!--
          快捷键提示。

          为什么要从 placeholder 里拿出来：placeholder 会被
          scrollHeight 量进去。侧边面板里输入框只有 130px 宽，
          「问点什么…（Enter 发送，Shift+Enter 换行）」会折成三行，
          输入框就变成了 69px 高 —— 而主会话是 26px。

          提示挪到这里（输入框下面一行小字），输入框就回到一行高，
          而快捷键说明没丢。主会话也是这么放的（.hints）。
        -->
        <div class="btw-hints">
          <span><kbd>Enter</kbd> 发送</span>
          <span><kbd>Shift</kbd>+<kbd>Enter</kbd> 换行</span>
        </div>
      </div>
    </aside>
  </el-drawer>
</template>

<script setup>
import { nextTick, ref, watch } from 'vue'
import { renderText, shouldStick } from '../lib/markdown'
import {
  clampPanelWidth,
  maxPanelWidth,
  readPanelWidth,
  savePanelWidth,
} from '../lib/panelWidth'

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
      autoSize()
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

/**
 * 拖动中 —— 更新 CSS 变量，不写盘。
 *
 * 每一帧都写 localStorage 是几十次 IO。
 *
 * 写变量而不是直接改 DOM：CSS 里有
 * ``.btw-drawer.el-drawer { width: var(--btw-panel-width) !important }``，
 * 变量才是唯一真值。直接改行内样式的话，Vue 下一次渲染会用 Element
 * 算出的值（没夹过边界的）盖回去。
 */
function onResize(_evt, size) {
  const v = clampPanelWidth(
    Math.min(size, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  if (typeof document !== 'undefined') {
    document.documentElement.style.setProperty('--btw-panel-width', `${v}px`)
  }
}

/**
 * 松手 —— 写盘。
 *
 * 写的是**夹过**的值。Element 自己只夹到 ``[4, 视口宽]``，
 * 4px 那种离谱值会被我们挡在外面。
 */
function onResizeEnd(_evt, size) {
  const v = clampPanelWidth(
    Math.min(size, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  if (typeof document !== 'undefined') {
    document.documentElement.style.setProperty('--btw-panel-width', `${v}px`)
  }
  savePanelWidth(PANEL_WIDTH_KEY, v)
}

/**
 * 面板宽度。
 *
 * 存在 localStorage 里，每次打开抽屉时恢复。Element 的 resizable
 * 只管「这一次的拖动」，不管「下次打开还是这个宽」。
 *
 * 宽度同时写进 CSS 变量 ``--btw-panel-width`` —— 抽屉的 size 属性
 * 读的就是它，所以重新打开时 Element 会自动用这个宽度。
 */
const PANEL_WIDTH_KEY = 'btw'
const PANEL_WIDTH_DEFAULT = 440
const panelWidth = ref(readPanelWidth(PANEL_WIDTH_KEY, PANEL_WIDTH_DEFAULT))

/** 把宽度写进 CSS 变量 —— 抽屉的 size 读它。 */
function applyPanelWidth() {
  if (typeof document === 'undefined') return
  const v = clampPanelWidth(
    Math.min(panelWidth.value, maxPanelWidth(window.innerWidth)),
    PANEL_WIDTH_DEFAULT
  )
  panelWidth.value = v
  document.documentElement.style.setProperty(
    '--btw-panel-width',
    `${v}px`
  )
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
      scrollToBottom()
      inputEl.value?.focus?.()
      autoSize()
      applyPanelWidth()
    } else {
      draft.value = ''
    }
  }
)

function submit() {
  const text = draft.value.trim()
  if (!text || props.running) return
  emit('send', text)
  draft.value = ''
  // 发送后立刻收回高度 —— 否则框会一直保持着刚才那几行的高度
  autoSize()
}

function onKey(e) {
  // Enter 发送, Shift+Enter 换行 —— 与主输入框一致
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    submit()
  }
}

/**
 * 自动高度。
 *
 * 跟主会话的 `autoSize()` 是**同一套逻辑**：先归零再读 scrollHeight，
 * 这样内容变短时框也能缩回去。少了归零那一步，框只会越长越高。
 *
 * 上限 120px（约 5 行）—— 侧边面板不高，输入区占太多会把消息列表
 * 挤没。
 */
function autoSize() {
  const el = inputEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 120) + 'px'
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
  输入区容器 —— 只负责留白和上边框。

  里面的结构跟主会话的 .input-wrap 一样（输入框 + 发送按钮在一个
  带边框的盒子里），所以两边看起来是同一套控件。

  **必须是 column 布局**：里面有两层 —— .btw-input-wrap 和
  .btw-hints（快捷键提示）。

  之前这里还留着 grid 时代的 `display: grid; grid-template-columns:
  1fr auto; gap: 8px; align-items: flex-end`。改成 flex 之后忘了清，
  结果 .btw-hints 变成了 .btw-input-wrap 的**并排兄弟** ——
  提示文字跑到了输入框右边（实测 x=1327，在容器外面），而且输入框
  被挤成 133px 宽。

  一行一个：容器 column，里面的 wrap 自己撑满。
 */
.btw-foot {
  display: flex;
  flex-direction: column;
  padding: 12px 14px;
  border-top: 1px solid var(--border);
  flex: 0 0 auto;
}

/*
  快捷键提示 —— 跟主会话的 .hints 一样，放输入框下面。

  放在 placeholder 里不行：placeholder 会被 scrollHeight 量进去。
  侧边面板的输入框只有 ~130px 宽，「问点什么…（Enter 发送，
  Shift+Enter 换行）」会折成三行，输入框就变成 69px 高。
 */
.btw-hints {
  font-size: 11px;
  color: var(--dim);
  margin-top: 7px;
  display: flex;
  gap: 13px;
}
.btw-hints kbd {
  background: var(--panel-3);
  border-radius: 3px;
  padding: 0 4px;
  font-family: ui-monospace, monospace;
}

/*
  输入区跟**主会话**的输入区是同一套结构：一个带边框的容器，里面左边
  是输入框、右边是发送按钮。

  原来这里是两个独立的格子（grid 两列），输入框和按钮各自带自己的
  边框 —— 同一个「输入 + 发送」在主会话和侧边面板里长得不一样，
  像是两个不同的产品。

  改成 .btw-input-wrap 之后：

      容器高 52px（跟主会话 .input-wrap 一致）
      输入框 26px（跟主会话 #input 一致）
      发送按钮 32px（跟主会话一致）

  为什么不用 Element 的 el-input type="textarea"：

  它包一层容器，高度写在**行内样式**上，而且 autosize 拿
  **placeholder** 去量高度 —— 「问点什么…（Enter 发送，Shift+Enter
  换行）」在 440px 面板里会折成两行，于是输入框天生就比一行高。

  实测（el-input → 原生 textarea）：

      输入框      47px → 26px
      发送按钮  67.6px → 32px

  原生 textarea 没有这个问题：高度完全由 autoSize() 决定，
  跟主会话是同一套逻辑（Composer.vue 里的 autoSize）。
*/
.btw-input-wrap {
  display: flex;
  gap: 10px;
  align-items: flex-end;
  background: var(--panel-2);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 9px 11px;
  /* 撑满整行 —— 不写的话 flex 子项会缩到内容宽度（实测 225px，
     输入框只剩 133px） */
  width: 100%;
  box-sizing: border-box;
}
.btw-input-wrap:focus-within { border-color: var(--user-bubble-border); }

.btw-input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: 0;
  color: var(--text);
  font: inherit;
  font-size: 14px;
  line-height: 1.55;
  padding: 2px;
  outline: none;
  resize: none;
  /* 一行的初始高度 —— autoSize() 挂载后会用 scrollHeight 接管 */
  height: 26px;
  overflow-y: hidden;
}
.btw-input::placeholder { color: var(--dim); }
.btw-input:disabled { cursor: not-allowed; }

/*
  按钮跟主会话的「发送」一样高（32px）。

  原来是 `height: 100%` —— 格子有多高按钮就有多高，而格子被
  textarea 撑到了 67px，按钮就跟着变成 67px。一个「发送」按钮
  跟输入框一样高，视觉上比正常状态大了三倍。

  现在是固定高度，靠容器的 align-items: flex-end 跟输入框底边对齐
  —— 跟主会话的 .input-wrap 一样。

  跟主会话的发送按钮逐项对齐：宽 58px、高 32px、字号 14px、
  padding 8px 15px、圆角 6px（Element 默认）。
 */
.btw-send,
.btw-send :deep(> span),
.btw-foot :deep(.btw-send) {
  height: 32px;
  margin: 0;
  flex: 0 0 auto;
  min-width: 58px;
  font-size: 14px;
  padding: 8px 15px;
}
</style>
