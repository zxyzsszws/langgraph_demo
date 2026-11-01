<template>
  <div id="composer">
    <div id="composer-inner">
      <div class="composer-rel">
        <!-- 命令提示：↑↓ 选择, Tab 或 Enter 补全 -->
        <div v-if="matches.length" class="cmds show">
          <div
            v-for="(c, i) in matches"
            :key="c.name"
            class="cmd"
            :class="{ on: i === cursor }"
            @mousedown.prevent="complete(c)"
          >
            <span class="cmd-name">{{ c.name }}</span>
            <span class="cmd-desc">{{ c.description }}</span>
          </div>
        </div>

        <div class="input-wrap">
          <!--
            textarea 保留原生，不换 el-input。

            原因：这里依赖 ``scrollHeight`` 做自动高度（autoSize），
            而 ``el-input type="textarea"`` 会包一层内部容器并把高度
            写在内层元素上，读 ``area.value.scrollHeight`` 拿到的是
            包装层的高度 —— 输入几行后就不再长高了。

            它已经不是“控件”问题：键盘处理（命令补全、方向键选历史、
            Esc 中止、Enter/Shift+Enter 区分）全部依赖原生事件。
            换组件只会把这些逻辑打碎。
          -->
          <textarea
            id="input"
            ref="area"
            v-model="text"
            rows="1"
            :placeholder="running ? '执行中…按 Esc 中止' : '输入消息，或 / 开头的命令…'"
            @keydown="onKeydown"
            @input="autoSize"
          />
          <el-button
            v-if="!running"
            type="primary"
            :disabled="!text.trim()"
            @click="submit"
          >
            发送
          </el-button>
          <el-button v-else type="danger" class="stop" @click="$emit('abort')">
            停止
          </el-button>
        </div>
      </div>

      <div class="hints">
        <span><kbd>Enter</kbd> 发送</span>
        <span><kbd>Shift</kbd>+<kbd>Enter</kbd> 换行</span>
        <span><kbd>↑</kbd> 历史</span>
        <span v-if="planDir" class="plan-hint" :title="'计划可写到 ' + planDir">
          plan: {{ planDir }}
        </span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { matchCommands, needsCompletion } from '../lib/commands'

const props = defineProps({
  commands: { type: Array, default: () => [] },
  running: { type: Boolean, default: false },
  planDir: { type: String, default: '' },
})
const emit = defineEmits(['send', 'command', 'abort'])

const text = ref('')
const area = ref(null)
const cursor = ref(0)
const history = ref([])
const historyIdx = ref(-1)

const commandNames = computed(() => props.commands.map((c) => c.name))
const matches = computed(() => matchCommands(text.value, props.commands))

watch(matches, () => {
  cursor.value = 0
})

function autoSize() {
  const el = area.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 220) + 'px'
}

onMounted(autoSize)

watch(
  () => props.running,
  () => nextTick(autoSize)
)

/**
 * Complete the highlighted command.
 *
 * Only the command *name* is replaced -- the rest of the line is kept, so
 * completing `/skill:pdf-tools` does not silently drop the argument.
 */
function complete(cmd) {
  const rest = text.value.trim().split(/\s+/).slice(1).join(' ')
  text.value = rest ? `${cmd.name} ${rest}` : cmd.name + ' '
  nextTick(() => {
    area.value?.focus()
    autoSize()
  })
}

function pushHistory(t) {
  if (!t) return
  if (history.value[history.value.length - 1] !== t) history.value.push(t)
  if (history.value.length > 100) history.value.shift()
  historyIdx.value = -1
}

function submit() {
  const raw = text.value.trim()
  if (!raw) return
  pushHistory(raw)
  text.value = ''
  autoSize()

  // 命令和普通消息走不同通道，由父组件决定。这里不做判断 ——
  // 前端不知道哪些命令需要等模型，猜错会让输入框卡住或双重发送。
  if (raw.startsWith('/')) emit('command', raw)
  else emit('send', raw)
}

/** Parent calls this when it decided a command produced no reply (e.g. /skill). */
function restoreIfEmpty(value) {
  if (!text.value) {
    text.value = value
    nextTick(autoSize)
  }
}
defineExpose({ focus: () => area.value?.focus(), restoreIfEmpty })

function onKeydown(e) {
  if (e.key === 'Escape' && props.running) {
    e.preventDefault()
    emit('abort')
    return
  }

  if (matches.value.length) {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      cursor.value = (cursor.value + 1) % matches.value.length
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      cursor.value = (cursor.value - 1 + matches.value.length) % matches.value.length
      return
    }
    if (e.key === 'Tab') {
      e.preventDefault()
      complete(matches.value[cursor.value])
      return
    }
  }

  if (e.key === 'Enter' && !e.shiftKey) {
    // 只有当命令名**还没打完**时才补全。完整的命令名必须直接执行，
    // 否则 `/skill:pdf-tools` + Enter 只会变成 `/skill `，参数被吃掉。
    if (matches.value.length && needsCompletion(text.value, commandNames.value)) {
      e.preventDefault()
      complete(matches.value[cursor.value])
      return
    }
    e.preventDefault()
    submit()
    return
  }

  if (e.key === 'ArrowUp' && !text.value.includes('\n') && history.value.length) {
    e.preventDefault()
    historyIdx.value =
      historyIdx.value < 0
        ? history.value.length - 1
        : Math.max(0, historyIdx.value - 1)
    text.value = history.value[historyIdx.value] || ''
    nextTick(autoSize)
    return
  }

  if (e.key === 'ArrowDown' && historyIdx.value >= 0) {
    e.preventDefault()
    historyIdx.value += 1
    if (historyIdx.value >= history.value.length) {
      historyIdx.value = -1
      text.value = ''
    } else {
      text.value = history.value[historyIdx.value]
    }
    nextTick(autoSize)
  }
}
</script>
