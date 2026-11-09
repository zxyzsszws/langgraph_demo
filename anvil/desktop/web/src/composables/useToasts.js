/**
 * 全局提示条 (toast)。
 *
 * **为什么从对话流里搬出来**
 * ==========================
 *
 * 以前提示条是 ``#chat-inner`` 里的一个 ``el-alert`` —— 也就是说它
 * **插在消息之间**。后果有三个:
 *
 * 1. **位置乱。** 用户刚发一条消息, 提示条出现在消息**下面**, 像是
 *    模型说的话。切个模型、改个名, 提示都混在对话流里, 分不清。
 * 2. **要滚动才能看到。** 对话长了以后, 提示条在下面, 用户得往下翻。
 * 3. **占地方。** 提示条把聊天区往下挤, 而且历史里永远留着 ——
 *    十条提示就是十段空白。
 *
 * 现在它在**屏幕正上方**固定, 显示几秒后自己消失。
 *
 * **为什么自己实现而不用 ElNotification**
 * ========================================
 *
 * ``ElNotification`` 是函数式 API, 要手动引它的 CSS (见 ``main.js``
 * 里 ``ElMessageBox`` 那段注释), 而且它的样式由 Element 的变量控制 ——
 * 换主题时得额外桥接一套。自己的组件用项目已有的 ``--bg`` /
 * ``--accent`` 等变量, 四套主题自动跟着变, 零额外依赖。
 *
 * **为什么是工厂函数而不是模块级单例**
 * ================================
 *
 * 模块级单例意味着**状态跨实例共享**: 测试里 mount 一次 App 弹了条
 * 错误提示, 下一个测试 mount 的 App 里那条提示还在 —— 而且因为带
 * 自动消失定时器, 它什么时候消失取决于上一个测试跑了多久, 于是
 * 测试变成"有时过有时不过"。
 *
 * 改成工厂: App.vue 在 setup 里建一个实例, 通过 prop 传给
 * ToastHost。同一个页面里它们共享一份, 不同实例互不干扰。
 */
import { ref } from 'vue'

/** 普通提示的自动消失时间 (毫秒)。 */
export const TOAST_TIMEOUT = 4000

/** 错误提示停留更久 —— 错误信息通常要读完。 */
export const TOAST_TIMEOUT_ERROR = 8000

/**
 * 超过这个长度就算「大块内容」。
 *
 * **为什么按字符数而不是按行数**
 * ==============================
 *
 * ``el-alert`` 的 ``title`` 是**单行**的, 内容长了会挤成一行, 顶栏
 * 被撑到几百像素高, 把下面的对话整个盖住 —— 而且中间的正文没法
 * 滚动, 用户只能看着一个被截断的开头。
 *
 * 命令输出 (``/skill`` 列技能、``/subagents`` 列子代理) 动辄几十行,
 * 塞进 alert 就是灾难。但也不能把「一句话的失败提示」也升级成弹窗 ——
 * 那样打断感太强。
 *
 * 所以按**字符数**切: 单行提示 (几十字) 用 alert; 成块的输出用弹窗。
 * 阈值取 160 —— 超过它基本就是多行内容了, 而一行 alert 在 560px 宽
 * 下大约能放 60~70 个中文字符, 160 已经明显超出一行。
 */
export const TOAST_LARGE_THRESHOLD = 160

/**
 * 大块内容的最大显示高度 (px)。
 *
 * 超过就滚动。弹窗再高就把整个屏幕吃掉了 —— 用户要滚动**两层**
 * (弹窗内 + 页面内) 才能看完, 很糟。
 */
export const TOAST_LARGE_MAX_HEIGHT = 320

/**
 * 创建提示条 store。
 *
 * @returns {{
 *   toasts: import('vue').Ref<Array<{
 *     id: string, text: string, error: boolean, large: boolean
 *   }>>,
 *   pushToast: (text:string, isError?:boolean, timeout?:number) => string,
 *   dismissToast: (id:string) => void,
 *   clearToasts: () => void,
 * }}
 */
export function createToasts() {
  let seq = 0

  const toasts = ref([])
  /** 每个 toast 的消失定时器。 */
  const timers = new Map()

  /**
   * 弹一条提示。
   *
   * @param {string} text 正文
   * @param {boolean} [isError] 是否是错误
   * @param {number} [timeout] 自定义停留时间 (毫秒)
   * @returns {string} toast 的 id
   */
  function pushToast(text, isError = false, timeout) {
    const id = `t-${++seq}-${Date.now().toString(36)}`
    const body = String(text ?? '')
    const isLarge = body.length > TOAST_LARGE_THRESHOLD

    // 新的大块内容**顶掉**旧的大块内容。
    //
    // 为什么在 store 里做, 而不是在组件里挑着显示
    // ==========================================
    //
    // 如果只是「同时只显示一条」, store 里会同时躺着好几条大块内容,
    // 于是组件必须记住哪条显示过、哪条被关过、哪条该接着显示 ——
    // 一堆状态, 而且关掉一条之后「下一条」会自己弹出来, 用户明明刚
    // 关掉, 又被弹一次。
    //
    // 直接在 store 里**只留最新的一条**, 状态就简单了: 大块内容永远
    // 只有一条, 关掉就是关掉, 不会自己回来。
    //
    // 代价: 连着跑两个命令时, 第一个的输出看不到了。但命令输出是
    // 「看一眼就过」的东西, 而反复弹窗是持续性骚扰 —— 选后者。
    if (isLarge) {
      for (const t of toasts.value) {
        if (t.large) dismissToast(t.id)
      }
    }

    toasts.value.push({
      id,
      text: body,
      error: !!isError,
      // 大块内容用弹窗, 短的用 alert。判定在**推入时**做一次, 存进
      // 数据里 —— 组件渲染时不用再算, 也不会因为组件更新而改变判定。
      large: isLarge,
    })

    // 大块内容不自动消失: 用户还没看完就没了, 比不显示更糟。
    // 它只能手动关掉 (弹窗有明确的关闭按钮)。
    if (!isLarge) {
      const ms = timeout ?? (isError ? TOAST_TIMEOUT_ERROR : TOAST_TIMEOUT)
      const timer = setTimeout(() => dismissToast(id), ms)
      timers.set(id, timer)
    }

    return id
  }

  /**
   * 让一条提示消失。
   *
   * 定时器也要清 —— 否则 toast 已经被手动关掉, 定时器还会再触发一次
   * (虽然 dismiss 是幂等的, 但白白占着 timer 表)。
   */
  function dismissToast(id) {
    const timer = timers.get(id)
    if (timer) {
      clearTimeout(timer)
      timers.delete(id)
    }
    const i = toasts.value.findIndex((t) => t.id === id)
    if (i >= 0) toasts.value.splice(i, 1)
  }

  /** 清掉所有提示 (切换会话时用)。 */
  function clearToasts() {
    for (const timer of timers.values()) clearTimeout(timer)
    timers.clear()
    toasts.value = []
  }

  return { toasts, pushToast, dismissToast, clearToasts }
}
