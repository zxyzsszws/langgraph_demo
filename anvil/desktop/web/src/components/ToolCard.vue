<template>
  <!--
    class 里必须同时带上"用户展开"和"状态"两类标记。

    踩过的坑: 模板只绑了 ``state``（running / ok / rejected / open），
    而 ``open`` 在 state 里意思是"被拒时自动展开"。用户点击写的是
    另一个局部 ref ``open``，名字撞在一起但互不相干。结果
    ``v-show="open"`` 把 display 设为空串，CSS 的
    ``.tool-body { display: none }`` 优先级更高，于是**点了展不开**，
    看起来像结果丢了。
  -->
  <div class="tool" :class="[state, { expanded: open }]" @click="open = !open">
    <div class="tool-head">
      <span class="tool-name">{{ tool.name }}</span>
      <span class="tool-args">{{ argsText }}</span>
      <span class="tool-status" :class="statusClass">{{ statusText }}</span>
    </div>

    <div v-show="open" class="tool-body" @click.stop>
      <!--
        子代理的补充参数 (``context`` / ``model``)。

        头部只显示「派给谁 + 干什么」 —— 那两行才是用户关心的。
        但这两个参数对**排查**很重要 (模型选错了模型? 上下文没传够?),
        所以展开时把它们列出来。

        其他工具不显示这个块 —— 它们的参数在头部一行已经说完了,
        再列一遍是噪音。
      -->
      <dl v-if="extraArgs.length" class="tool-extra">
        <template v-for="e in extraArgs" :key="e.key">
          <dt>{{ e.key }}</dt>
          <dd>{{ e.value }}</dd>
        </template>
      </dl>
      <!--
        结果展示分三档, 都**不做 Markdown 渲染**。

        工具结果里大量是 JSON / SQL DDL / 源码 / 目录列表 —— 带 ``|`` 的
        表格行、``#`` 开头的注释、``---`` 分隔线。按 Markdown 渲染会把这些
        当成语法: 表格错乱、凭空出现标题、分隔线变横条, 比原样显示更难读,
        而且丢掉列对齐。所以正文一律 pre-wrap 等宽纯文本。

        但"一律纯文本"也有代价: 一大坨 JSON 挤在一起, 换行全靠原文。
        所以对两类结构清晰的结果做**纯排版层面**的增强 (不解析语义):
          - JSON: 已经含换行才格式化, 单行紧凑 JSON 才 json 美化
          - read: 把 ``%6d\\t`` 行号列拆成独立一栏, 便于对齐
      -->
      <template v-if="kind === 'code'">
        <div class="tcl-row" v-for="(ln, i) in codeLines" :key="i">
          <span class="tcl-no">{{ ln.no }}</span>
          <span class="tcl-src">{{ ln.text }}</span>
        </div>
      </template>
      <pre v-else-if="prettyJson" class="tcl-json">{{ prettyJson }}</pre>
      <template v-else>{{ bodyText }}</template>

      <!--
        子代理的对话在**独立线程**里 —— 卡片上这段只是最终报告的摘要。
        想看它到底怎么做的, 得去子代理面板。

        这个按钮只在「子代理跑过」时出现 —— 没跑完 (running) 时点进去
        也没东西可看。
      -->
      <el-button
        v-if="toolName === 'subagent' && result && !result.rejected"
        size="small"
        text
        class="tcl-sub-open"
        @click.stop="$emit('open-subagent')"
      >
        查看子代理对话
      </el-button>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  message: { type: Object, required: true },
})

const emit = defineEmits(['open-subagent'])

const open = ref(false)

const tool = computed(() => props.message.tool || {})
const result = computed(() => props.message.toolResult)
const toolName = computed(() => tool.value.name || '')

/**
 * Rejected calls open automatically -- the reason is what the user needs.
 *
 * ``open`` here is a **state name**, not the user's toggle. It's kept for
 * the pre-existing CSS contract; the user toggle adds ``expanded``.
 */
const state = computed(() => {
  const r = result.value
  if (!r) return 'running'
  if (r.rejected) return 'rejected open'
  return r.ok ? 'ok' : 'failed'
})

/** Show the argument that matters for this tool, not the whole JSON. */
const argsText = computed(() => {
  const { name, args } = tool.value
  if (!args) return ''
  if (['bash', 'read', 'write', 'edit'].includes(name) && args.command) {
    return args.command
  }
  if (['read', 'write', 'edit'].includes(name) && args.path) return args.path
  // 搜索类工具只显示检索式 —— num_results 是默认值, 每天都看一遍没意义
  if (name === 'web_search' && args.query) return args.query
  if (name === 'fetch_url' && args.url) return args.url
  // 子代理: 派给谁 + 干什么。其余参数 (context / model) 是补充,
  // 展开后能看到。
  if (name === 'subagent') {
    const who = args.agent || '(未指定)'
    const what = args.task ? ` — ${args.task}` : ''
    return `${who}${what}`
  }
  return Object.entries(args)
    .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
    .join(' ')
})

const statusClass = computed(() => {
  const r = result.value
  if (!r) return 'run'
  if (r.rejected) return 'bad'
  return r.ok ? 'ok' : 'bad'
})

const statusText = computed(() => {
  const r = result.value
  if (!r) return '执行中…'
  if (r.rejected) return '被拦截'
  if (!r.ok) return '失败'
  return r.duration_ms ? `${r.duration_ms}ms` : '完成'
})

const bodyText = computed(() => {
  const r = result.value
  if (!r) return ''
  return r.content || '(空)'
})

/**
 * Extra arguments worth showing in the expanded body.
 *
 * Only ``subagent`` has any: the header shows "who" and "what", but
 * ``context`` and ``model`` are what you need when a delegation
 * misbehaves. Other tools keep their arguments in the header line.
 */
const extraArgs = computed(() => {
  if (toolName.value !== 'subagent') return []
  const args = tool.value.args || {}
  const out = []
  if (args.context) out.push({ key: 'context', value: String(args.context) })
  if (args.model) out.push({ key: 'model', value: String(args.model) })
  return out
})

/**
 * ``read`` results look like ``      1\timport os``.
 *
 * Splitting the number into its own <span> lets CSS dim it and keep the
 * source column flush left. Doing it here rather than with a regex in CSS
 * because the number width varies with line count.
 */
const kind = computed(() => {
  if (toolName.value !== 'read') return 'text'
  return /^\s*\d+\t/m.test(bodyText.value) ? 'code' : 'text'
})

const codeLines = computed(() => {
  if (kind.value !== 'code') return []
  return bodyText.value.split('\n').map((raw) => {
    const m = raw.match(/^\s*(\d+)\t(.*)$/)
    return m ? { no: m[1], text: m[2] } : { no: '', text: raw }
  })
})

/**
 * Pretty-print **single-line** JSON only.
 *
 * Two reasons to leave multi-line alone: the text is already laid out by
 * the producer, and re-serialising can change key order on some engines.
 *
 * The cap is on **output lines**, not input characters. A compact
 * ``[1,1,1,...]`` of 6KB expands to 3000 lines -- one <pre> is cheap, but
 * the user gets a wall of scroll anyway, so it's not worth re-laying-out.
 */
const prettyJson = computed(() => {
  const t = bodyText.value
  if (kind.value === 'code') return ''
  if (t.length > 20000) return ''
  const s = t.trim()
  if (!s.startsWith('{') && !s.startsWith('[')) return ''
  // Already multi-line: leave the producer's layout intact.
  if (s.includes('\n')) return ''
  try {
    const out = JSON.stringify(JSON.parse(s), null, 2)
    if (!out) return ''
    // Count lines without splitting into an array twice.
    let lines = 1
    for (let i = 0; i < out.length; i++) if (out.charCodeAt(i) === 10) lines++
    return lines > 400 ? '' : out
  } catch {
    return ''
  }
})
</script>
