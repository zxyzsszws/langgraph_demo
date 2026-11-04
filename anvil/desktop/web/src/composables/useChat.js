/**
 * Chat state: messages, streaming, abort.
 *
 * The streaming path is the delicate part. Three invariants:
 *
 * 1. **Batch DOM updates per animation frame.** `marked` + `DOMPurify` +
 *    `innerHTML` is a full re-render; doing it per token stalls long replies.
 * 2. **Flush on `done` *and* when the stream ends.** Missing either leaves a
 *    truncated final message on screen.
 * 3. **Tool results arrive as separate events**, not attached to their call,
 *    so they are matched by `call_id` against the tool card already rendered.
 */
import { computed, reactive, ref } from 'vue'
import { api, parseSSE } from '../lib/api'
import { renderText } from '../lib/markdown'

let seq = 0
const nextId = (prefix = 'm') => `${prefix}-${++seq}-${Date.now().toString(36)}`

export function useChat(getThreadId, hooks) {
  const messages = ref([])
  const running = ref(false)
  const notes = ref([])
  let abortCtrl = null

  /**
   * 提示条去哪儿。
   *
   * ``hooks.onNote`` 存在时走它 (主对话: 飘到屏幕上方), 否则留在本地
   * ``notes`` 里 (btw: 面板自己的上下文, 不该飘到屏幕顶部去)。
   *
   * **为什么不统一**
   * ==============
   *
   * btw 面板的提示是**面板内**的事 —— 「清空失败」「还没有会话」。
   * 飘到屏幕顶部会让人以为主对话出问题了。主对话的提示是**全局**的
   * —— 「模型已切到 X」「删除失败」。两者语义不同, 去向就该不同。
   */
  function addNote(text, isError = false) {
    if (hooks?.onNote) {
      hooks.onNote(text, isError)
      return
    }
    notes.value.push({ id: nextId('n'), text, error: isError })
    hooks?.onAppend?.()
  }

  function addMessage(msg) {
    const m = { id: nextId(), createdAt: Date.now() / 1000, ...msg }
    messages.value.push(m)
    return m
  }

  /**
   * Load a stored conversation.
   *
   * History stores a tool call and its result as **two separate entries**,
   * while the live path receives them as two events and merges them by
   * `call_id`. Without the same merge here, every replayed tool card stays
   * stuck on "executing" -- the result is present but never attached.
   */
  function replaceMessages(list) {
    seq = 0
    const out = []
    const byCallId = new Map()

    for (const raw of list || []) {
      const m = {
        id: nextId(),
        createdAt: raw.created_at || 0,
        ...raw,
      }

      if (m.type === 'tool_result') {
        const callId = m.result?.call_id
        const card = callId ? byCallId.get(callId) : null
        if (card) card.toolResult = m.result
        continue
      }

      if (m.type === 'tool_call' && m.tool?.call_id) {
        byCallId.set(m.tool.call_id, m)
      }
      out.push(m)
    }
    messages.value = out
  }

  function clear() {
    messages.value = []
    notes.value = []
  }

  /**
   * 把当前正在流式的气泡**封口**。
   *
   * 任何工具事件到来说的都只能是“正文到此为止”。不在每个出口各写一遍
   * ``last.streaming = false``, 因为那条逻辑已经因为“只看最后一条”而
   * 错过一次: 最后一条是 tool_result 时, 前面那个还在 streaming 的
   * 正文气泡就被漏掉了, 后续 token 继续往它里拼。
   */
  function sealStreaming() {
    for (const m of messages.value) {
      if (m.streaming) m.streaming = false
    }
  }

  /**
   * Find the assistant text bubble currently being streamed.
   *
   * A run can emit several text segments (text, tool call, more text), so the
   * target is "the last text message", created on demand.
   */
  function streamingTarget() {
    const last = messages.value[messages.value.length - 1]
    if (last && last.role === 'assistant' && last.type === 'text' && last.streaming) {
      return last
    }
    return addMessage({ role: 'assistant', type: 'text', content: '', streaming: true })
  }

  /**
   * Handle one SSE event.
   *
   * The wire format is `{type, data}` -- every payload field lives under
   * `data`, not at the top level. Assuming flat events made tool cards render
   * with an empty name and never leave "running".
   */
  function handleEvent(ev) {
    // Wire format is `{type, data}` -- every payload field lives under
    // `data`, not at the top level. Assuming flat events renders tool cards
    // with an empty name and a status stuck at "running".
    const d = ev.data || {}
    switch (ev.type) {
      case 'start':
        break

      case 'token': {
        const target = streamingTarget()
        target.content += d.delta || ''
        hooks?.onAppend?.()
        break
      }

      case 'thinking': {
        // 思考过程挂在**同一条**气泡上，不进 content。
        //
        // 分开存的两个理由: 前端要折叠它（和正文不同的展示），而且它
        // 不该参与"这条消息说了什么"的判断。
        //
        // 空 delta 直接跳过: 否则会凭空造出一个空气泡（内容空、思考也空）。
        // 服务端已经过滤了空的, 但前端不该依赖这一点 —— 别的端也可能
        // 发这个事件。
        const delta = d.delta || ''
        if (!delta) break
        const target = streamingTarget()
        target.reasoning = (target.reasoning || '') + delta
        hooks?.onAppend?.()
        break
      }

      case 'tool_start': {
        // Close the current text bubble so the tool card lands after it.
        //
        // 用 sealStreaming() 而不是只看最后一条: 上一段正文不在末尾时
        // (中间夹了 tool_result 之类), 只看 last 会漏掉它, 后续 token
        // 会继续往那个已经“结束”的气泡里拼。
        sealStreaming()

        addMessage({
          role: 'assistant',
          type: 'tool_call',
          tool: {
            call_id: d.call_id || '',
            name: d.name || '',
            args: d.args || {},
          },
          toolResult: null,
        })
        hooks?.onToolStart?.(d)
        hooks?.onAppend?.()
        break
      }

      case 'tool_end': {
        const callId = d.call_id
        // Results reference their call by id; scan backwards because the
        // matching card is always recent and this stays O(1) in practice.
        for (let i = messages.value.length - 1; i >= 0; i--) {
          const m = messages.value[i]
          if (m.type === 'tool_call' && m.tool?.call_id === callId) {
            m.toolResult = d
            break
          }
        }
        // 工具返回后模型会接着说 —— 必须开**新**气泡。
        //
        // 不封口的话, 下一串 token 会落到工具调用前那个正文气泡上
        // (它当时已经被封过, 但 streamingTarget() 只看最后一条消息,
        // 而最后一条现在是 tool_call 卡片 —— 这种不一致会让是否复用
        // 气泡取决于消息顺序, 表现时好时坏)。
        sealStreaming()
        hooks?.onToolEnd?.(d)
        hooks?.onAppend?.()
        break
      }

      case 'done': {
        finishStreaming()
        break
      }

      case 'error':
        finishStreaming()
        addNote(d.message || '出错了', true)
        break

      case 'note':
        addNote(d.message || '')
        break

      case 'aborted': {
        // Server confirms the cancel. Stop the caret so the bubble does not
        // look like it is still generating.
        finishStreaming()
        addNote('已中止')
        break
      }

      default:
        break
    }
  }

  function finishStreaming() {
    for (const m of messages.value) {
      if (m.streaming) m.streaming = false
    }
  }

  async function consumeStream(resp) {
    const reader = resp.body.getReader()
    const decoder = new TextDecoder()
    let rest = ''

    // The stream itself already carries a `done` event; relying on reader EOF
    // alone would leave the last chunk unrendered when the server closes fast.
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      const text = decoder.decode(value, { stream: true })
      const parsed = parseSSE(text, rest)
      rest = parsed.rest
      for (const ev of parsed.events) handleEvent(ev)
    }

    const tail = decoder.decode()
    if (tail) {
      for (const ev of parseSSE(tail, rest).events) handleEvent(ev)
    }
    finishStreaming()
  }

  /**
   * 发一条消息。
   *
   * @param {string} content 真正发给模型的正文。
   * @param {object} [opts]
   * @param {string} [opts.mode] 模式覆盖。
   * @param {string} [opts.display] 界面上显示的文本。
   *
   *   **发送内容 ≠ 显示内容**。典型场景是 ``/skill:<name> 我的问题``:
   *   发给模型的是一整篇技能正文 + 问题, 而用户只想在说“我的问题”。
   *   不分开的话, 用户气泡里会出现 500 字的技能正文, 自己说的话被
   *   没在底下。
   */
  async function send(content, mode, opts = {}) {
    if (running.value) {
      abort()
      return
    }
    const threadId = getThreadId()
    if (!threadId) return

    addMessage({
      role: 'user',
      type: 'text',
      content: opts.display || content,
      // 标记“这条气泡显示的不是模型实际收到的内容” —— 以后想看原文
      // 时还能展示, 现在先不渲染。
      ...(opts.display ? { shown: true } : {}),
    })
    hooks?.onAppend?.(true)

    running.value = true
    const ctrl = new AbortController()
    abortCtrl = ctrl

    try {
      // 端点可配: 旁路问答 (/btw) 复用同一套流式逻辑, 只换路径。
      // 复制一份 consumeStream 会让"工具结果合并""done 时 flush"
      // 这些细节有两处要维护, 迟早不一致。
      const path = hooks?.endpoint?.(threadId) || `/api/sessions/${threadId}/messages`
      const resp = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content, mode, stream: true }),
        signal: ctrl.signal,
      })

      if (!resp.ok) {
        let msg = resp.statusText
        try {
          msg = (await resp.json())?.error?.message || msg
        } catch {
          /* non-JSON error body */
        }
        throw new Error(msg)
      }
      await consumeStream(resp)
    } catch (e) {
      if (e.name === 'AbortError') addNote('已中止')
      else addNote('请求失败: ' + e.message, true)
    } finally {
      running.value = false
      abortCtrl = null
      finishStreaming()
      hooks?.onDone?.()
    }
  }

  /**
   * Stop the run.
   *
   * Asking the server matters: dropping only the browser connection leaves
   * the graph running, so it keeps writing checkpoints for a turn the user
   * believes they cancelled -- the next message then sees phantom history.
   * The local abort follows anyway so the UI unfreezes even if the request
   * fails (server already gone, network down).
   */
  function abort() {
    const threadId = getThreadId()
    if (threadId) {
      // Fire and forget: never let a failed cancel block the UI.
      api.post(`/api/sessions/${threadId}/abort`).catch(() => {})
    }
    abortCtrl?.abort()
  }

  async function loadHistory(threadId) {
    const data = await api.get(`/api/sessions/${threadId}/messages`)
    replaceMessages(data.messages || [])
  }

  /**
   * 界面上是不是空的。
   *
   * 提示条被**转走**时 (``hooks.onNote`` 存在) 不算: 它已经飘到屏幕
   * 上方去了, 不占聊天区。此时只看消息。
   *
   * 否则「刚弹过一条提示」会让空状态闪一下 —— 用户明明什么都没说,
   * 界面却先显示「输入消息开始」再被撑开。
   */
  const notesAreLocal = !hooks?.onNote
  const isEmpty = computed(
    () => messages.value.length === 0 && (notesAreLocal ? notes.value.length === 0 : true)
  )

  return {
    messages,
    running,
    notes,
    isEmpty,
    send,
    abort,
    clear,
    loadHistory,
    replaceMessages,
    addNote,

    /**
     * 测试专用: 直接喂一条 SSE 事件。
     *
     * ``handleEvent`` 是整个流式状态机的入口, 但外面只能通过 ``send()``
     * 间接驱动 —— 那需要真的跑一个 fetch。封口规则 (工具事件必须切断
     * 当前流式气泡) 最值得测, 因为它曾因“只看最后一条”而错过。
     *
     * 下划线开头: 生产代码不该用。
     */
    _handleEventForTest: handleEvent,
  }
}
