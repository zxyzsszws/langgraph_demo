<template>
  <!--
    DOM 结构必须和 styles/main.css 对齐:
    .msg > (.avatar + .body > (.who + .text))
    右侧对齐靠 .msg.user 的 flex-direction: row-reverse —— 加元素时
    镜像会自动生效, 不用给每个子元素写右对齐规则。
  -->
  <div class="msg" :class="{ user: isUser, ai: !isUser }">
    <div class="avatar" :class="isUser ? 'user' : 'ai'">{{ isUser ? '你' : 'A' }}</div>
    <div class="body">
      <div class="who">
        <span>{{ who }}</span>
        <!--
          时间只在有真实值时显示。早期会话没有时间戳（那时没记录），
          显示 1970 或空白都比分不清哪个更误导人。
        -->
        <span v-if="stamp" class="time" :title="fullTime">{{ stamp }}</span>
        <button class="copy-msg" title="复制这条消息" @click="copyAll">
          {{ copied ? '已复制' : '复制' }}
        </button>
      </div>
      <!--
        思考过程。默认折叠。

        为什么折叠而不是直接显示: 它可能比答案长好几倍, 展开会把正文
        挤出屏幕。用户想看细节时点一下 —— 不给默认展开的选项, 因为
        默认状态是"每次都要划过去"的成本。
      -->
      <details v-if="!isUser && message.reasoning" class="think">
        <summary>
          <span class="think-label">思考过程</span>
          <span class="think-meta">{{ reasoningSize }}</span>
        </summary>
        <div class="think-body" v-text="message.reasoning" />
      </details>

      <!--
        用户消息用 v-text, 不做 Markdown 渲染。
        用户粘贴含 | 或 # 的文本时不该变成表格/标题 —— 那不是他的意思。
      -->
      <div v-if="isUser" ref="bodyRef" class="text plain" v-text="message.content" />
      <!--
        正文为空时不渲染容器。

        踩过的坑: 带 thinking 的回合会先产出一条只有 reasoning、content 为
        空的 AI 消息。无差别渲染 ``.text.md`` 会得到一个**空气泡** ——
        看上去像“回复丢了”, 实际上内容全在下面的思考块里。
      -->
      <div v-else-if="message.content" ref="bodyRef" class="text md" v-html="html" />
      <span v-if="message.streaming" class="caret" />
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { renderText } from '../lib/markdown'
const props = defineProps({
  message: { type: Object, required: true },
})

const isUser = computed(() => props.message.role === 'user')
const who = computed(() => (isUser.value ? '你' : 'anvil'))

const html = computed(() => (isUser.value ? '' : renderText(props.message.content)))

/**
 * 思考过程的体量提示。
 *
 * 折叠时至少要能看出"这段有多长", 否则用户不知道值不值得展开。
 * 用字符数而不是行数 —— 中文一行能有几十个字, 行数会严重低估。
 */
const reasoningSize = computed(() => {
  const n = (props.message.reasoning || '').length
  if (!n) return ''
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k 字` : `${n} 字`
})

/** `HH:MM` for today, `MM-DD HH:MM` otherwise. */
const stamp = computed(() => {
  const t = Number(props.message.createdAt || 0)
  if (!t) return ''
  const d = new Date(t * 1000)
  const now = new Date()
  const hhmm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  if (sameDay) return hhmm
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${hhmm}`
})

const fullTime = computed(() => {
  const t = Number(props.message.createdAt || 0)
  return t ? new Date(t * 1000).toLocaleString() : ''
})

const copied = ref(false)
async function copyAll() {
  // 复制的永远是**原始 Markdown**，不是渲染后的 HTML —— 粘到别处
  // 才有格式，而不是一堆标签或丢掉的表格。
  try {
    await navigator.clipboard.writeText(props.message.content || '')
    copied.value = true
    setTimeout(() => (copied.value = false), 1400)
  } catch {
    copied.value = false
  }
}

const bodyRef = ref(null)

/**
 * Attach copy buttons after the HTML lands.
 *
 * Why imperative: marked produces arbitrary markup, so there is no template
 * to hang a per-<pre> component on. Why skipped while streaming: the block is
 * re-rendered every frame, which makes the button flicker and loses focus.
 */
function attachCopyButtons() {
  const root = bodyRef.value
  if (!root || props.message.streaming) return
  root.querySelectorAll('pre').forEach((pre) => {
    if (pre.querySelector('.copy')) return
    const btn = document.createElement('button')
    btn.className = 'copy'
    btn.type = 'button'
    btn.textContent = '复制'
    btn.addEventListener('click', (e) => {
      e.stopPropagation()
      const code = pre.querySelector('code')?.textContent ?? ''
      navigator.clipboard
        ?.writeText(code)
        .then(() => {
          btn.textContent = '已复制'
          btn.classList.add('done')
          setTimeout(() => {
            btn.textContent = '复制'
            btn.classList.remove('done')
          }, 1400)
        })
        .catch(() => {
          btn.textContent = '失败'
        })
    })
    pre.appendChild(btn)
  })
}

watch(
  () => [props.message.content, props.message.streaming],
  async () => {
    await nextTick()
    attachCopyButtons()
  },
  { immediate: true }
)
</script>
