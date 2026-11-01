<template>
  <!--
    旁路问答 (/btw) 的侧边面板。

    为什么是侧边抽屉而不是居中弹窗: 用户往往想「一边看主对话一边问」——
    居中弹窗会盖住主对话, 关掉才能看, 关掉又问不了。抽屉留出主对话。

    为什么不是第三个主区域: btw 是临时性的, 用完就该消失。做成常驻布局
    会让它看起来像正式功能, 用户会以为对话存下来了。
  -->
  <Teleport to="body">
    <div v-if="visible" class="btw-mask" @click.self="$emit('close')">
      <aside class="btw-panel" role="dialog" aria-label="旁路问答">
        <header class="btw-head">
          <div class="btw-title">
            <span class="btw-badge">btw</span>
            <span class="btw-sub">旁路问答 · 不进入主对话</span>
          </div>
          <div class="btw-acts">
            <button
              class="act"
              title="清空这段问答"
              :disabled="!messages.length"
              @click="$emit('clear')"
            >
              清空
            </button>
            <button class="act" title="关闭 (Esc)" @click="$emit('close')">✕</button>
          </div>
        </header>

        <div ref="listEl" class="btw-body">
          <div v-if="!messages.length" class="btw-empty">
            <div>随口问一句，不打扰主线。</div>
            <div class="btw-hint">这里没有工具，不会读写文件，回答也不进主对话历史。</div>
          </div>

          <template v-for="m in messages" :key="m.id">
            <div v-if="m.role === 'user'" class="btw-msg user">
              <div class="btw-bubble">{{ m.content }}</div>
            </div>
            <div v-else class="btw-msg">
              <div class="btw-bubble" :class="{ streaming: m.streaming }">{{ m.content }}</div>
            </div>
          </template>

          <div v-for="n in notes" :key="n.id" class="btw-note" :class="{ error: n.error }">
            {{ n.text }}
          </div>
        </div>

        <div class="btw-foot">
          <textarea
            ref="inputEl"
            v-model="draft"
            class="btw-input"
            rows="2"
            placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"
            :disabled="running"
            @keydown="onKey"
          />
          <button
            v-if="running"
            class="btw-send stop"
            title="停止"
            @click="$emit('abort')"
          >
            ■
          </button>
          <button
            v-else
            class="btw-send"
            :disabled="!draft.trim()"
            @click="submit"
          >
            发送
          </button>
        </div>
      </aside>
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { shouldStick } from '../lib/markdown'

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

/**
 * 只在新内容到来时滚到底，且**仅在用户本来就在底部时**。
 *
 * 用户往上翻看前文时如果还强制滚动，就没法阅读了 —— 这与主聊天区用
 * 同一个 shouldStick 判定。
 */
function scrollToBottom() {
  const el = listEl.value
  if (!el) return
  el.scrollTop = el.scrollHeight
}

watch(
  () => props.messages.map((m) => m.content).join(''),
  async () => {
    const el = listEl.value
    if (!el) return
    const stick = shouldStick(el, false)
    await nextTick()
    if (stick) scrollToBottom()
  }
)

// 打开时聚焦输入框、关掉时清掉草稿。
// 草稿不清会让"上次想说的话"在下一次打开时突然出现, 像幽灵输入。
watch(
  () => props.visible,
  async (v) => {
    if (v) {
      await nextTick()
      inputEl.value?.focus()
      scrollToBottom()
      document.addEventListener('keydown', onGlobalKey)
    } else {
      draft.value = ''
      document.removeEventListener('keydown', onGlobalKey)
    }
  }
)

/**
 * 初始就是打开状态时, watch 不会触发 —— 必须手动补一次。
 *
 * ``watch(() => props.visible)`` 只在**变化**时跑。面板初次挂载时如果
 * 已经是 visible=true (测试里常见, 也可能来自 URL 直达), 聚焦和 Esc
 * 监听都不会生效, 表现为"按钮能点但 Esc 没反应"。ConfirmDialog 踩过
 * 同一个坑。
 */
onMounted(() => {
  if (props.visible) {
    inputEl.value?.focus()
    document.addEventListener('keydown', onGlobalKey)
  }
})

function onGlobalKey(e) {
  if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
  }
}

onBeforeUnmount(() => document.removeEventListener('keydown', onGlobalKey))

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
