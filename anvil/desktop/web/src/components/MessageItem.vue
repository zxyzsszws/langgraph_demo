<template>
  <!--
    DOM 结构必须和 styles/main.css 对齐:
    .msg > .body > (.who + .text)

    右侧对齐靠 .msg.user 的 flex-direction: row-reverse —— 加元素时
    镜像会自动生效, 不用给每个子元素写右对齐规则。

    **没有头像**
    ==============

    以前左边有个 26px 的方块头像, 里面写「你」(用户) 或「A」(助手)。
    去掉的理由:

    1. **「你」是废话。** 用户自己的消息, 谁都知道是自己的 —— 还要
       再标一遍, 是在替用户做阅读。
    2. **「A」更糟。** 单个字母看不出是什么。而且助手气泡本来就有
       「anvil」这个署名, 再配一个「A」是同一件事说两遍。
    3. **占地方。** 每条消息左边空出 26px + 11px 间距, 长对话里
       这些空白加起来很显眼, 而它们承载的信息量是零。

    靠**位置**区分就够了: 用户的靠右 (row-reverse + 右对齐气泡),
    助手的靠左。用户扫一眼位置就知道谁在说话。
  -->
  <div class="msg" :class="{ user: isUser, ai: !isUser }">
    <div class="body">
      <div class="who">
        <!--
          署名只给助手 —— 用户的「你」去掉了。

          靠左右位置就能分清谁在说话 (用户的整行靠右), 用户自己的
          消息再标一遍「你」是多余的。助手留着「anvil」是因为
          长对话里需要一眼认出哪段是模型说的 —— 它没有位置暗示
          (模型消息都是靠左的)。
        -->
        <span v-if="!isUser">{{ who }}</span>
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
const who = computed(() => 'anvil')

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
