<template>
  <!--
    根元素不能再用 id="app" —— public/index.html 里的挂载点已经是 #app,
    再套一层同 id 的元素会形成 #app > #app。外层是 flex 容器, 内层默认
    flex: 0 1 auto, 于是只长到内容宽度, 右边空出 300px 左右。
  -->
  <div class="shell">
    <AppSidebar
      :visible="sidebarVisible"
      :sessions="sessions"
      :workspaces="workspaces"
      :active-id="threadId"
      :width="sidebarWidth.effective.value"
      :min-width="sidebarWidth.MIN_WIDTH"
      :max-width="sidebarWidth.MAX_WIDTH"
      @new-session="newSession"
      @open-session="openSession"
      @rename-session="renameSession"
      @remove-session="removeSession"
      @archive-session="archiveSession"
      @add-workspace="openPicker"
      @remove-workspace="removeWorkspace"
      @start-drag="sidebarWidth.startDrag"
      @set-width="sidebarWidth.setWidth"
      @reset-width="sidebarWidth.setWidth(sidebarWidth.DEFAULT_WIDTH)"
    />

    <main id="main">
      <TopBar
        :thread-id="threadId"
        :mode="mode"
        :model="model"
        :models="models"
        :theme="theme"
        :themes="themes"
        @toggle-sidebar="sidebarVisible = !sidebarVisible"
        @set-mode="switchMode"
        @set-model="switchModel"
        @show-context="openContext"
        @set-theme="switchTheme"
      />

      <div id="chat" ref="chatEl">
        <div id="chat-inner">
          <div v-if="isEmpty" class="empty">
            <div class="empty-title">anvil</div>
            <div class="empty-sub">输入消息开始，或 <code>/</code> 查看命令</div>
          </div>

          <!--
            只渲染两类东西: 工具卡片和普通消息。

            ``tool_result`` 必须显式排掉。历史接口把它作为**独立条目**
            返回 (``_convert`` 按消息类型分开), 由 ``replaceMessages``
            按 ``call_id`` 合并到对应卡片上。合并成功时它已被 continue
            掉; 但万一 ``call_id`` 对不上 (旧数据、工具结果没有 call_id),
            它会漏到这里。

            以前这里写的是 ``v-else`` —— 于是任何未知类型都会掉进
            ``MessageItem``, 渲染成一拖工具结果正文。这是个等着被触发
            的坑: 想当然的 ``v-else`` 会把"不认识的"当成"普通消息"。
          -->
          <template v-for="m in messages" :key="m.id">
            <ToolCard
              v-if="m.type === 'tool_call'"
              :message="m"
              @open-subagent="openSubagents"
            />
            <MessageItem
              v-else-if="m.type !== 'tool_result'"
              :message="m"
            />
          </template>

          <!--
            提示条不再插在对话流里。

            它以前是这里的 el-alert —— 于是提示会出现在消息**下面**,
            看起来像模型说的话, 而且历史里永远留着。现在统一搬到屏幕
            正上方 (见 ToastHost), 显示几秒后自己消失。

            btw 面板的提示仍然留在面板里 —— 那是**面板自己的**上下文,
            飘到屏幕顶部会让人以为主对话出问题了。
          -->
        </div>
      </div>

      <Composer
        ref="composerEl"
        :commands="commands"
        :running="running"
        :plan-dir="planDir"
        @send="onSend"
        @command="onCommand"
        @abort="abort"
      />
    </main>

    <DirectoryPicker
      ref="pickerEl"
      :visible="pickerVisible"
      @close="pickerVisible = false"
      @pick="addWorkspace"
    />

    <ContextPanel
      v-model:debug="ctxDebug"
      :visible="ctxVisible"
      :data="ctxData"
      :error="ctxError"
      :msg-limit="CTX_MSG_LIMIT"
      @close="ctxVisible = false"
    />

    <BtwPanel
      :visible="btwVisible"
      :messages="btwMessages"
      :notes="btwNotes"
      :running="btwRunning"
      @close="btwVisible = false"
      @send="btwSend"
      @abort="btwAbort"
      @clear="btwClear"
    />

    <SubagentPanel
      :visible="subagentVisible"
      :runs="subagentRuns"
      :detail="subagentDetail"
      :detail-id="subagentDetailId"
      :loading-id="subagentLoadingId"
      @close="subagentVisible = false"
      @refresh="loadSubagentRuns"
      @load="loadSubagentDetail"
    />

    <!--
      提示条挂在 body 上 (teleport), 所以放在 .shell 外面也无所谓 ——
      fixed 定位本来就相对视口。
    -->
    <ToastHost :store="toasts" />

  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { api } from './lib/api'
import { useChat } from './composables/useChat'
import { askConfirm } from './composables/useConfirm'
import { shouldStick } from './lib/markdown'
import { THEMES, getTheme, setTheme } from './lib/theme'
import { createToasts } from './composables/useToasts'
import { useSidebarWidth } from './composables/useSidebarWidth'
import AppSidebar from './components/AppSidebar.vue'
import BtwPanel from './components/BtwPanel.vue'
import Composer from './components/Composer.vue'
import ContextPanel from './components/ContextPanel.vue'
import DirectoryPicker from './components/DirectoryPicker.vue'
import MessageItem from './components/MessageItem.vue'
import SubagentPanel from './components/SubagentPanel.vue'
import ToastHost from './components/ToastHost.vue'
import TopBar from './components/TopBar.vue'
import ToolCard from './components/ToolCard.vue'

const CTX_MSG_LIMIT = 8
const STORAGE_KEY = 'anvil.threadId'

// 确认弹窗的状态。全应用共用一份 —— 同一时刻只该有一个确认框。

const sidebarVisible = ref(true)

/**
 * 侧栏宽度。
 *
 * 宽度写在 ``--sidebar-width`` 这个 CSS 变量上, 而不是直接改侧栏元素的
 * style —— CSS 变量能同时作用到 ``#sidebar`` 和拖动条, 两者不会脱节。
 */
const sidebarWidth = useSidebarWidth({
  visible: () => sidebarVisible.value,
  viewportWidth: () => (typeof window !== 'undefined' ? window.innerWidth : 0),
})
const threadId = ref('')
const mode = ref('build')
const model = ref('')
const models = ref([])
const commands = ref([])
const skills = ref([])
const themes = THEMES
// 初始值来自 main.js 里已经执行过的 initTheme()，两边读的是同一个模块状态
const theme = ref(getTheme())
const sessions = ref([])
const workspaces = ref([])
const pickerVisible = ref(false)
const pickerEl = ref(null)
const planDir = ref('')

const chatEl = ref(null)
const composerEl = ref(null)

const ctxVisible = ref(false)
const ctxDebug = ref(false)
const ctxData = ref(null)
const ctxError = ref('')

/**
 * 提示条 store。
 *
 * 建在组件里 (而不是模块级单例): 不同实例互不干扰, 测试里也不会
 * 上一条提示泄漏到下一个用例。
 */
const toasts = createToasts()
const pushToast = toasts.pushToast
const clearToasts = toasts.clearToasts

const {
  messages,
  running,
  isEmpty,
  send,
  abort,
  clear,
  loadHistory,
  addNote,
  replaceMessages,
} = useChat(() => threadId.value, {
  onAppend: (force) => scrollBottom(force),
  // 主对话的提示飘到屏幕上方, 不插在聊天流里。
  onNote: (text, isError) => pushToast(text, isError),
  // 子代理跑完 → 刷新运行列表。
  //
  // 开始时刷新一次 (跑之前列表里还没有这次 run), 结束时再刷一次
  // (状态从「运行中」变成实际 verdict)。
  onToolStart: (d) => {
    if (d?.name === 'subagent') loadSubagentRuns()
  },
  onToolEnd: (d) => {
    if (d?.name === 'subagent') loadSubagentRuns()
  },
  onDone: () => {
    loadSessions()
    loadSubagentRuns()
  },
})

/**
 * 旁路问答的独立状态。
 *
 * 用的是**另一套** useChat 实例, 不是主对话的:
 * - 消息列表分开 → 主对话窗口不会出现题外话
 * - running 分开 → 主对话跑着时仍可提问 (服务端 btw 不做 busy 检查)
 * - 端点换成 /btw
 *
 * 用一个实例共享 messages 也能"实现", 但那样每次切换会话都得小心
 * 别把 btw 历史清掉, 而且主对话的 loadHistory 会顺手抹掉它。
 */
const {
  messages: btwMessages,
  running: btwRunning,
  notes: btwNotes,
  send: btwSendRaw,
  abort: btwAbortRaw,
  loadHistory: btwLoadHistory,
  addNote: btwAddNote,
} = useChat(() => threadId.value, {
  endpoint: (tid) => `/api/sessions/${tid}/btw`,
})

const btwVisible = ref(false)

/**
 * 子代理面板的状态。
 *
 * 与 btw 面板**完全分开** —— 子代理的对话是另一棵树 (每个 run 一个
 * 独立线程), 混在一起就分不清哪句话是谁说的。
 */
const subagentVisible = ref(false)
const subagentRuns = ref([])
const subagentDetail = ref([])
const subagentDetailId = ref('')
const subagentLoadingId = ref('')

/** 拉会话派过的子代理清单。 */
async function loadSubagentRuns() {
  if (!threadId.value) {
    subagentRuns.value = []
    return
  }
  try {
    const data = await api.get(`/api/sessions/${threadId.value}/subagents`)
    subagentRuns.value = data.subagents || []
  } catch {
    // 拉不到就显示空 —— 不该因为后端不支持而报个错
    subagentRuns.value = []
  }
}

/** 拉某个子代理 run 的完整对话。 */
async function loadSubagentDetail(runId) {
  if (!threadId.value || !runId) return
  subagentLoadingId.value = runId
  try {
    const data = await api.get(
      `/api/sessions/${threadId.value}/subagents/${runId}/messages`
    )
    subagentDetail.value = data.messages || []
    subagentDetailId.value = runId
  } catch {
    subagentDetail.value = []
    subagentDetailId.value = runId
  } finally {
    subagentLoadingId.value = ''
  }
}

/** 打开子代理面板。 */
async function openSubagents() {
  if (!threadId.value) {
    addNote('还没有会话', true)
    return
  }
  subagentVisible.value = true
  await loadSubagentRuns()
}

async function openBtw() {
  if (!threadId.value) {
    addNote('还没有会话，先发一条消息', true)
    return
  }
  btwVisible.value = true
  // 每次打开都从服务端拉一次: 用户可能在另一个标签页问过, 而且
  // 关闭面板不清空历史, 靠这里恢复。
  try {
    const data = await api.get(`/api/sessions/${threadId.value}/btw`)
    btwMessages.value.length = 0
    for (const m of data.messages || []) {
      btwMessages.value.push({ ...m, id: m.id || `btw-${btwMessages.value.length}` })
    }
  } catch {
    // 拉不到就当空白开始 —— 不该因为恢复失败而打不开面板
  }
}

function btwSend(text) {
  btwSendRaw(text, mode.value)
}

function btwAbort() {
  btwAbortRaw()
}

async function btwClear() {
  if (!threadId.value) return
  const ok = await askConfirm({
    title: '清空旁路问答？',
    // 键名是 ``message`` 不是 ``body``。写成 body 的话正文是空的，
    // 弹窗里只剩一行标题，用户不知道清空的到底是什么。
    message: '这段问答会从服务端删除，主对话不受影响。',
    confirmText: '清空',
    danger: true,
  })
  if (!ok) return
  let res
  try {
    res = await api.del(`/api/sessions/${threadId.value}/btw`)
  } catch (e) {
    btwAddNote('清空失败: ' + e.message, true)
    return
  }
  // 服务端说没删掉东西时不能装作成功 —— 本地清空后一刷新又全回来,
  // 用户会以为是缓存问题而不是删除失败。
  if (res && res.cleared === false) {
    btwAddNote('没有可清空的问答。', false)
  }
  btwMessages.value.length = 0
}

// ---------------------------------------------------------------- 滚动
function scrollBottom(force = false) {
  const el = chatEl.value
  if (!el) return
  if (shouldStick(el, force)) el.scrollTop = el.scrollHeight
}

// 只看消息条数: 提示条已经不在聊天流里了, 不该影响滚动。
watch(
  () => messages.value.length,
  () => nextTick(() => scrollBottom())
)

// ---------------------------------------------------------------- 目录
async function loadCatalog() {
  try {
    const [tools, cmds, modes, mdls, sk] = await Promise.all([
      api.get('/api/tools'),
      api.get('/api/commands'),
      api.get('/api/modes'),
      api.get('/api/models'),
      // 技能不是命令, 但要用来判断“用户是不是把技能名当命令打了” ——
      // 那样才能提示 "/skill:<name>" 而不是干巴巴的“未知命令”。
      api.get('/api/skills').catch(() => ({ skills: [] })),
    ])
    commands.value = cmds.commands || []
    models.value = mdls.models || []
    skills.value = sk.skills || []
    void tools
    void modes
  } catch (e) {
    console.warn('catalog failed:', e)
  }
}

async function loadSessions() {
  try {
    // 带上归档的：列表要能显示"显示归档"的数量，否则归档完就再也看不到
    const d = await api.get('/api/sessions?limit=50&include_archived=true')
    sessions.value = d.sessions || []
  } catch (e) {
    addNote('加载会话列表失败: ' + e.message, true)
  }
}

async function loadWorkspaces() {
  try {
    const d = await api.get('/api/workspaces')
    workspaces.value = d.workspaces || []
  } catch (e) {
    console.warn('workspaces failed:', e)
  }
}

// ---------------------------------------------------------------- 会话
/**
 * Create a session **inside** a workspace.
 *
 * A session cannot exist without one: the workspace decides the tool root, so
 * a session with no binding has no idea where to read or write. Previously it
 * was optional and the "current workspace" could be switched later -- that is
 * removed on purpose (see store.set_session_workspace's note).
 *
 * @param workspaceId Which workspace to create it in. Falls back to the first
 *   one when called from the generic "+ 新建" button.
 */
async function newSession(workspaceId) {
  let target = workspaceId
  if (!target) {
    target = activeWorkspaceId.value || workspaces.value[0]?.workspace_id
  }
  if (!target) {
    addNote('先添加一个工作区，再新建会话', true)
    openPicker()
    return
  }
  try {
    const s = await api.post('/api/sessions', {
      title: '',
      agent_profile: mode.value,
      workspace_id: target,
    })
    sessions.value.unshift(s)
    await loadWorkspaces()
    await openSession(s.thread_id)
  } catch (e) {
    addNote('新建失败: ' + e.message, true)
  }
}

/** Workspace of the open session -- what "+ 新建" should inherit. */
const activeWorkspaceId = computed(() => {
  const s = sessions.value.find((x) => x.thread_id === threadId.value)
  return s?.workspace_id || ''
})

async function openSession(id) {
  threadId.value = id
  try {
    localStorage.setItem(STORAGE_KEY, id)
  } catch {
    /* storage may be blocked; the app still works */
  }

  const meta = sessions.value.find((s) => s.thread_id === id)
  if (meta) {
    if (meta.agent_profile) mode.value = meta.agent_profile
    model.value = meta.model || model.value
  }

  clear()
  // 上一会话的提示条不能留着 —— 切走了还飘着「模型已切到 X」会误导。
  clearToasts()
  // 子代理面板也要跟着切 —— 否则展开的是上一个会话的子代理对话。
  subagentRuns.value = []
  subagentDetail.value = []
  subagentDetailId.value = ''
  try {
    await loadHistory(id)
    await loadSubagentRuns()
    await nextTick()
    scrollBottom(true)
  } catch (e) {
    addNote('加载历史失败: ' + e.message, true)
  }
}

async function renameSession({ threadId: id, title }) {
  try {
    const updated = await api.patch(`/api/sessions/${id}`, { title })
    const s = sessions.value.find((x) => x.thread_id === id)
    if (s) Object.assign(s, updated)
  } catch (e) {
    addNote('改名失败: ' + e.message, true)
  }
}

async function removeSession(id) {
  const sess = sessions.value.find((x) => x.thread_id === id)
  const name = sess?.title || id
  // 删除会连 checkpoint 一起清 —— 必须二次确认。
  // 用自定义弹窗而不是原生 confirm: 后者阻塞整个页面, 正在跑的
  // SSE 流也会跟着卡住。
  //
  // 确认框要说清楚**级联**范围: 会话 + 它的旁路问答 + 它派过的子代理
  // 对话。少说一条, 用户就以为只删了眼前这一段。
  const ok = await askConfirm({
    title: '删除会话',
    message: `「${name}」的消息会一并清除，无法恢复。旁路问答和这个会话派出的子代理对话也会一起删掉。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return

  try {
    await api.del(`/api/sessions/${id}`)
    sessions.value = sessions.value.filter((x) => x.thread_id !== id)

    // 删掉的正是当前会话：清空界面，否则会继续往已删会话发消息
    if (threadId.value === id) {
      threadId.value = ''
      try {
        localStorage.removeItem(STORAGE_KEY)
      } catch {
        /* ignore */
      }
      clear()
      // 旁路面板和子代理面板也属于这个会话 —— 不清的话, 它们会显示
      // 已经不存在的数据 (刷新后才消失)。
      btwMessages.value.length = 0
      subagentRuns.value = []
      subagentVisible.value = false
    }
  } catch (e) {
    addNote('删除失败: ' + e.message, true)
  }
}

/**
 * Archive instead of delete.
 *
 * Archive keeps the checkpoints: the session disappears from the list but the
 * conversation is still there. Delete is irreversible, so the mildly-destructive
 * action deserves a cheap path -- otherwise people learn to fear the list.
 */
/**
 * Archive or restore.
 *
 * Archive keeps the checkpoints: the session leaves the default list but the
 * conversation is untouched. That is the point -- delete is irreversible, so
 * the mildly-destructive action deserves a cheap, reversible path.
 */
async function archiveSession(id, archived = true) {
  try {
    const updated = await api.post(`/api/sessions/${id}/archive`, { archived })
    const row = sessions.value.find((x) => x.thread_id === id)
    if (row) Object.assign(row, updated)
    addNote(archived ? '已归档（数据保留，勾选「显示归档」可恢复）' : '已取消归档')

    if (archived && threadId.value === id) {
      threadId.value = ''
      try {
        localStorage.removeItem(STORAGE_KEY)
      } catch {
        /* ignore */
      }
      clear()
    }
  } catch (e) {
    addNote('归档失败: ' + e.message, true)
  }
}

async function switchMode(next) {
  if (next === mode.value || !threadId.value) {
    mode.value = next
    return
  }
  try {
    const r = await api.post(`/api/sessions/${threadId.value}/mode`, { mode: next })
    planDir.value = r.plan_dir || ''
    mode.value = next
    addNote(
      next === 'plan'
        ? `已切到 plan 模式（只能写 ${r.plan_dir || '计划目录'}）`
        : '已切到 build 模式（全工具）'
    )
    loadSessions()
  } catch (e) {
    addNote('切换模式失败: ' + e.message, true)
  }
}

async function switchModel(next) {
  if (!next || !threadId.value) return
  try {
    const r = await api.patch(`/api/sessions/${threadId.value}`, { model: next })
    model.value = r.model
    const s = sessions.value.find((x) => x.thread_id === threadId.value)
    if (s) Object.assign(s, r)
    addNote(`模型已切到 ${r.model}`)
  } catch (e) {
    addNote('切换模型失败: ' + e.message, true)
    // 回滚下拉框，否则显示与实际不一致
    const s = sessions.value.find((x) => x.thread_id === threadId.value)
    model.value = s?.model || model.value
  }
}

// ---------------------------------------------------------------- 主题
/**
 * 切换主题。
 *
 * 只改 `<html data-theme>` 和 localStorage，不碰任何组件状态 ——
 * 配色全部走 CSS 变量，组件不需要知道主题存在。
 *
 * 不写 addNote：主题切换是即时可见的视觉反馈，再弹一条提示反而
 * 撞在正在读的内容上。
 */
function switchTheme(next) {
  theme.value = setTheme(next)
}

// ---------------------------------------------------------------- 工作区
function openPicker() {
  pickerVisible.value = true
}

/**
 * Register a directory chosen from the picker.
 *
 * The path always comes from browsing the filesystem, never from a text
 * field: a typo used to surface only at the first tool call, where the error
 * ("file does not exist") points nowhere near the actual mistake.
 */
async function addWorkspace(path) {
  if (!path) return
  try {
    const w = await api.post('/api/workspaces', { path })
    workspaces.value.unshift(w)
    addNote(`已添加工作区 ${w.name}（${w.path}）`)
  } catch (e) {
    addNote('添加工作区失败: ' + e.message, true)
  }
}

async function removeWorkspace(id) {
  const ws = workspaces.value.find((w) => w.workspace_id === id)
  const count = sessions.value.filter((x) => x.workspace_id === id).length
  // 级联删除: 工作区没了, 里面的会话也一起没。
  //
  // 确认框必须说清楚 —— 用户以为只是「从列表里去掉一个目录」,
  // 结果对话全没了, 那是数据损失而不是惊喜。
  const hint = count
    ? `下面 ${count} 个会话会一并删除（连同它们的旁路问答和子代理对话），无法恢复。`
    : '这个工作区下没有会话。'
  const ok = await askConfirm({
    title: '删除工作区',
    message: `「${ws?.name || id}」将从列表移除。目录本身不会被删除。${hint}`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  try {
    await api.del(`/api/workspaces/${id}`)
    workspaces.value = workspaces.value.filter((w) => w.workspace_id !== id)
    await loadSessions()
    // 当前会话可能刚被级联删掉了 —— 界面不能还停在一个不存在的会话上。
    if (threadId.value && !sessions.value.some((x) => x.thread_id === threadId.value)) {
      threadId.value = ''
      try {
        localStorage.removeItem(STORAGE_KEY)
      } catch {
        /* ignore */
      }
      clear()
      btwMessages.value.length = 0
      subagentRuns.value = []
      subagentVisible.value = false
    }
  } catch (e) {
    addNote('删除工作区失败: ' + e.message, true)
  }
}

// ---------------------------------------------------------------- 发送
async function onSend(text, display) {
  if (!threadId.value) await newSession('')
  if (!threadId.value) return
  await send(text, mode.value, display ? { display } : {})
}

/**
 * 从 ``/skill:<name> 我的问题`` 里取回“我的问题”。
 *
 * 取不到就返回空串 —— 调用方会退回显示完整 prompt。宁可显示多了,
 * 也不要显示一个猜错的文本。
 */
function skillQuery(line) {
  const s = line.trim()
  const m = s.match(/^\/skill:([^\s]+)\s+(.+)$/)
  if (m) return m[2].trim()
  // ``/skill <name> 问题`` 这种空格写法
  const m2 = s.match(/^\/skill\s+(\S+)\s+(.+)$/)
  return m2 ? m2[2].trim() : ''
}

async function onCommand(line) {
  // /btw 不走 /api/commands: 它是**持续对话**, 不是一次性命令。
  // 命令层一次调用返回一段文本, 而这里要开一条独立的流式通道。
  const cmd = line.trim()
  // 词边界必须显式: 没有边界符时 /btwxyz 也会被当成 /btw。
  if (/^\/btw(?:[\s]|$)/.test(cmd)) {
    // --clear / -c 只清空, 不打开面板
    if (/(?:^|\s)(?:--clear|-c)(?:\s|$)/.test(cmd)) {
      await btwClear()
      return
    }
    await openBtw()
    return
  }

  // /subagent-runs —— 打开子代理**运行记录**面板。
  //
  // 名字故意跟 /subagents 区分开:
  // - ``/subagents``  列出**可用的**子代理定义 (有哪些能派)
  // - ``/subagent-runs`` 列出**已派过的** (这个会话里跑过什么)
  //
  // 两个概念混在一个命令里, 用户每次都要猜现在是哪个意思。
  if (/^\/subagent-runs(?:[\s]|$)/.test(cmd)) {
    await openSubagents()
    return
  }

  try {
    // thread_id 是必需的：/compact 得知道压哪个会话。不传的话服务端会
    // 明确报"没有绑定会话"，而不是静默压错对象。
    const r = await api.post('/api/commands', {
      line,
      cwd: '',
      thread_id: threadId.value || '',
    })
    // 有 ``prompt`` 的命令，正文是**给模型**的，不是给界面看的。
    //
    // ``/skill:<name>`` 的 output 是整篇技能正文，拼进 prompt 又发一遍。
    // 两边都显示的话，界面上会出现一大段重复文本，而用户真正想看的是
    // “技能加载了，问题发出去了”。所以这种情况只给一行确认。
    if (r.handled && r.prompt) {
      const skillName = (r.name === 'skill' && line.split(':')[1]?.split(/\s/)[0]) || ''
      addNote(skillName ? `已加载技能 ${skillName}` : '已执行', false)
    } else if (r.handled && r.output) {
      addNote(r.output, r.exit_code !== 0)
    } else if (r.error) {
      addNote(r.error, true)
    } else if (!r.handled) {
      // 没被任何命令认领 —— 必须吭声。
      //
      // 踩过的坑: 以前这里什么都不做, 于是 /pdf-tools (一个技能名,
      // 不是命令) 发出去后**毫无反应**。用户只能猜是没实现、还是坏了。
      // 静默失败比报错更难查。
      //
      // 提示里直接给出正确写法: 绝大多数情况是“想用技能但打错了前缀”。
      const name = line.trim().replace(/^\/+/, '').split(/[\s:]/)[0]
      const known = skills.value.some((s) => s.name === name)
      if (known) {
        addNote(`「${name}」是技能, 不是命令。用 /skill:${name} 加载。`, true)
      } else {
        addNote(`未知命令: ${line.trim()}。输入 / 查看全部命令。`, true)
      }
    }

    // /compact 改的是服务端历史区间，本地消息列表还是旧的。不重载的话
    // 用户会看到压缩成功、但界面上还是一大堆消息，以为没生效。
    if (r.handled && /^\/compact/.test(line.trim())) {
      await loadHistory(threadId.value)
      if (ctxVisible.value) await loadContext()
    }

    // 命令不产生对话消息；模型相关的命令走普通消息通道
    //
    // 显示用户**自己说的那句**，而不是拼好的 prompt: 后者含整篇技能
    // 正文。用户气泡里冒出 500 字技能文档、自己问的话被没在底下,
    // 根本看不出“我到底问了什么”。
    if (r.handled && r.prompt) {
      const asked = skillQuery(line) || r.prompt
      await onSend(r.prompt, asked)
    }
  } catch (e) {
    addNote('命令执行失败: ' + e.message, true)
  }
}

// ---------------------------------------------------------------- 上下文
async function openContext() {
  if (!threadId.value) {
    addNote('还没有会话，先发一条消息', true)
    return
  }
  ctxVisible.value = true
  await loadContext()
}

async function loadContext() {
  ctxData.value = null
  ctxError.value = ''
  const qs = ctxDebug.value ? `?debug=1&messages=${CTX_MSG_LIMIT}` : ''
  try {
    ctxData.value = await api.get(`/api/sessions/${threadId.value}/context${qs}`)
  } catch (e) {
    ctxError.value = '读取失败: ' + e.message
  }
}

watch(ctxDebug, () => {
  if (ctxVisible.value) loadContext()
})

/** Esc closes the context panel; Composer handles its own Esc while running. */
function onGlobalKey(e) {
  if (e.key === 'Escape' && ctxVisible.value) ctxVisible.value = false
}

// ---------------------------------------------------------------- 启动
onMounted(async () => {
  window.addEventListener('keydown', onGlobalKey)
  await Promise.all([loadCatalog(), loadWorkspaces()])
  await loadSessions()

  // 恢复上次打开的会话 —— 刷新页面不该丢上下文
  let last = null
  try {
    last = localStorage.getItem(STORAGE_KEY)
  } catch {
    /* ignore */
  }
  const target = sessions.value.some((s) => s.thread_id === last)
    ? last
    : sessions.value[0]?.thread_id
  if (target) await openSession(target)
  else composerEl.value?.focus()
})
</script>
