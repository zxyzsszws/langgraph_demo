<!--
  屏幕正上方的提示条。

  为什么固定在屏幕上方而不是塞进聊天流:
  提示是**瞬时反馈**, 不是对话内容。混在消息流里会被误读成模型的话,
  而且历史里永远留着 —— 十条提示就是十段空白。

  为什么用 teleport:
  这个组件在 App.vue 里渲染, 但它需要 ``position: fixed`` 相对**视口**
  定位。放在 ``#main`` 里有风险: 祖先只要有 ``transform`` /
  ``filter`` / ``perspective``, fixed 就会相对那个祖先定位而不是视口。
  当前没有, 但这是隐式依赖 —— teleport 到 body 把这个风险彻底去掉。

  **两种形态**
  ==============

  | 内容 | 形态 |
  |------|------|
  | 短 (一行) | 顶部的 el-alert, 几秒后自己消失 |
  | 长 (成块) | 居中的 el-dialog, 手动关闭 |

  为什么长内容不能也用 alert:
  ``el-alert`` 的 ``title`` 是**单行**的。命令输出 (``/skill`` 列技能、
  ``/subagents`` 列子代理) 动辄几十行, 塞进 alert 会把顶栏撑到几百
  像素高, 把下面的对话整个盖住 —— 而且正文没法滚动, 用户只能看着
  一个被截断的开头。

  为什么长内容不用「自动消失」:
  用户还没读完就没了, 比不显示更糟。所以它只能手动关。

  ``.sysnote`` 类名保留: 现有测试靠它定位 (未知命令要吭声等)。
-->
<template>
  <teleport to="body">
    <!-- 短提示: 顶部横幅 -->
    <div class="toast-host" role="status" aria-live="polite">
      <el-alert
        v-for="t in smallToasts"
        :key="t.id"
        class="sysnote toast"
        :class="{ error: t.error }"
        :title="t.text"
        :type="t.error ? 'error' : 'info'"
        closable
        show-icon
        @close="dismissToast(t.id)"
      />
    </div>

    <!--
      长内容: 居中弹窗。

      刻意**不用** el-dialog 的默认插槽去塞正文 —— 那会让正文继承
      el-dialog 的 padding, 跟工具卡片的 monospace 排版对不上。
      这里用 body 插槽自己控制。
    -->
    <el-dialog
      :model-value="largeOpen"
      :title="largeTitle"
      width="min(760px, calc(100vw - 48px))"
      class="toast-dialog"
      append-to-body
      @update:model-value="(v) => { if (!v) closeLarge() }"
    >
      <pre class="toast-body">{{ largeText }}</pre>

      <template #footer>
        <div class="toast-foot">
          <span class="toast-meta">{{ largeMeta }}</span>
          <span class="spacer" />
          <el-button @click="copyLarge">复制</el-button>
          <el-button type="primary" @click="closeLarge">关闭</el-button>
        </div>
      </template>
    </el-dialog>
  </teleport>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  /**
   * 提示条 store。
   *
   * 由 App.vue 创建并传进来, 而不是组件自己 new 一份 —— 因为弹提示的
   * 是 App.vue 里的各种操作 (删会话、切模型、跑命令), 它们要弹到
   * **同一个**提示条里。组件自己建一份的话, 弹出来的提示没人看见。
   */
  store: { type: Object, required: true },
})

const toasts = computed(() => props.store.toasts.value)
const dismissToast = (id) => props.store.dismissToast(id)

/** 只有短提示走顶部横幅。 */
const smallToasts = computed(() => toasts.value.filter((t) => !t.large))

// ---------------------------------------------------------------- 大块内容
//
// 同时只显示一个大块内容 —— 这条不变量由 **store** 保证 (新的大块内容
// 会顶掉旧的), 组件这边不需要再挑, 也就不会出现「关掉一条又弹出一
// 条」的情况。

const largeToast = computed(() => toasts.value.find((t) => t.large) || null)
const largeOpen = computed(() => !!largeToast.value)
const largeText = computed(() => largeToast.value?.text ?? '')
const largeTitle = computed(() =>
  largeToast.value?.error ? '命令执行失败' : '命令输出'
)
const largeMeta = computed(() => {
  const t = largeToast.value
  if (!t) return ''
  const lines = t.text.split('\n').length
  return `${lines} 行 · ${t.text.length} 字符`
})

function closeLarge() {
  if (largeToast.value) dismissToast(largeToast.value.id)
}

async function copyLarge() {
  try {
    await navigator.clipboard.writeText(largeText.value)
  } catch {
    /* clipboard may be unavailable (insecure context) */
  }
}
</script>
