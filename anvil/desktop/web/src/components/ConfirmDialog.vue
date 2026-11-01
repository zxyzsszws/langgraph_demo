<template>
  <!--
    二次确认弹窗。

    为什么不用原生 confirm():
      1. 阻塞主线程 —— confirm 弹出期间整个页面停止响应, SSE 流也会卡住
      2. 样式完全由浏览器决定, 深色主题里突然弹出一块白色系统框, 很割裂
      3. 桌面端显示 origin 域名, 移动端完全不显示域名 —— 无法用文案打消顾虑
      4. 无法自动化测试 (Playwright 要单独挂 dialog 处理器)

    用法见 useConfirm.js。
  -->
  <Teleport to="body">
    <div v-if="open" class="modal-mask" @click.self="cancel" @keydown.esc="cancel">
      <div
        class="modal"
        role="alertdialog"
        aria-modal="true"
        :aria-labelledby="titleId"
        :aria-describedby="bodyId"
      >
        <h3 :id="titleId" class="modal-title">{{ title }}</h3>
        <p :id="bodyId" class="modal-body">{{ message }}</p>

        <div class="modal-acts">
          <!--
            取消在前、确认在后 —— 与系统对话框一致, 用户的肌肉记忆在右边。
            危险操作把确认按钮染红。
          -->
          <button ref="cancelBtn" class="modal-btn" @click="cancel">
            {{ cancelText }}
          </button>
          <button
            class="modal-btn primary"
            :class="{ danger }"
            @click="ok"
          >
            {{ confirmText }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '确认' },
  message: { type: String, default: '' },
  confirmText: { type: String, default: '确定' },
  cancelText: { type: String, default: '取消' },
  /** 危险操作 (删除类) —— 确认按钮变红 */
  danger: { type: Boolean, default: false },
})

const emit = defineEmits(['confirm', 'cancel'])

const cancelBtn = ref(null)
const uid = Math.random().toString(36).slice(2, 8)
const titleId = `modal-title-${uid}`
const bodyId = `modal-body-${uid}`

function ok() {
  emit('confirm')
}
function cancel() {
  emit('cancel')
}

/**
 * 打开时把焦点移到"取消"上, 并挂上 Esc / Enter。
 *
 * 默认焦点给取消, 不是确认 —— 删除这类不可逆操作, 用户敲回车时
 * 应该是"没打算删"而不是"手滑删了"。
 */
async function activate() {
  await nextTick()
  cancelBtn.value?.focus()
  document.addEventListener('keydown', onKey)
}

function deactivate() {
  document.removeEventListener('keydown', onKey)
}

watch(() => props.open, (v) => (v ? activate() : deactivate()))

// 组件挂载时可能已经是打开状态 (open 初始为 true)。watch 不监听初始值,
// 光靠 watch 会漏掉这种情况: 弹窗显示了, 但 Esc 没反应、焦点也没进去。
onMounted(() => {
  if (props.open) activate()
})

function onKey(e) {
  if (e.key === 'Escape') {
    e.preventDefault()
    cancel()
  } else if (e.key === 'Enter') {
    e.preventDefault()
    ok()
  }
}

onBeforeUnmount(deactivate)
</script>
