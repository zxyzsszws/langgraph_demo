/**
 * 侧栏宽度（可拖拉调整）。
 *
 * 为什么要有这个
 * ==============
 *
 * 侧栏默认 260px，但内容差异很大：会话标题长、需要看路径的时候 260px
 * 不够；只想看列表的时候 260px 又太占地方。以前只有两个选择 —— 用它，
 * 或者改 CSS 重来。
 *
 * 为什么要自己写而不是用现成组件
 * ==============================
 *
 * 拖动条要在**边框上**（分隔线所在的那几像素）。现有 resizer 组件大多
 * 自己带一条有宽度的把手，放在内容**外面**，于是侧栏和主区之间会出现
 * 额外的空隙 —— 而本项目的布局里那一条线是 `#sidebar` 的 border-right，
 * 不能再加一条边（见 frontend.md「一个 box 套了七个边框」）。
 *
 * 所以这里的做法是：把手**绝对定位在边框上**，自己不占布局宽度。
 *
 * 边界
 * ====
 *
 * 上下限必须是**硬边界**，不能只靠 CSS 的 min/max：
 *
 * - 太窄：`.brand-logo` 会被压扁，标题挤成两行，整个侧栏看着像坏了
 * - 太宽：主对话区被挤到没地方写字
 *
 * 用 CSS 兜底 + JS 再夹一次。CSS 兜底是"样式计算阶段"的保险（拖到
 * 极端值时不会闪），JS 夹一次是"最终落库值"的保险（写进 localStorage
 * 的必须是夹过的值，否则下次读出来就是越界的）。
 *
 * 持久化
 * ======
 *
 * 宽度存在 localStorage，键名独立。为什么不用现有的 `anvil.threadId`
 * 那个键：不同用途的东西挤在一个键里，改一个就影响另一个。分开存，
 * 互不干扰。
 *
 * 存的是**夹过的**值。所以下次打开侧栏不会是上次拖出来的越界宽度。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

/** 最小宽度：再窄 logo 就变形了。 */
export const MIN_WIDTH = 180
/** 最大宽度：再宽主对话区就没地方写字了。 */
export const MAX_WIDTH = 520
/** 默认宽度：跟 CSS 里的 #sidebar 初始值一致。 */
export const DEFAULT_WIDTH = 260

const STORAGE_KEY = 'anvil.sidebarWidth'

/**
 * 把宽度夹到合法区间。
 *
 * 单独抽出来是因为有两处要用（读出来时、拖动时），而两处必须夹得
 * 一模一样 —— 不然会出现"存的是 900，显示的是 520"这种对不上的状态。
 *
 * 坏值一律回默认宽度，**不是**最小宽度。
 *
 * 踩过的坑: 原来写的是 ``Number.isFinite(Number(value))``。但
 * ``Number(null)`` 是 0, ``Number('')`` 也是 0 —— 两者都**有限**,
 * 于是 null 会被夹成 MIN_WIDTH 而不是默认值。侧栏宽度变成 180px
 * 而不是 260px, 而且看起来"能用", 很难联想到是这里错了。
 *
 * 第二处坑: 把 ``n <= 0`` 也当成「坏值」是不对的。
 *
 * 拖动时会算出越界的中间值 —— 从 380px 往左拖 400px, 中间值是
 * -20。那不是「坏值」, 是「拖过头了」, 应该夹到 MIN_WIDTH。
 * 当成坏值处理的话, 侧栏会**弹回默认宽度** (260px) —— 拖到底
 * 反而变宽了, 完全是反的。
 *
 * 所以只有 null / undefined / 空串 / NaN / Infinity 才算坏值;
 * 别的数字（哪怕是 0 或负数）都按越界夹。
 */
export function clampWidth(value) {
  if (value === null || value === undefined || value === '') return DEFAULT_WIDTH
  const n = Number(value)
  if (!Number.isFinite(n)) return DEFAULT_WIDTH
  return Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, Math.round(n)))
}

/**
 * 从 localStorage 读回宽度。
 *
 * 读不到 / 值坏了 / 越界 → 回到默认值。绝不能因为一个坏值就让侧栏
 * 变成 0 宽或者撑爆屏幕。
 */
export function readStoredWidth() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (raw === null) return DEFAULT_WIDTH
    return clampWidth(raw)
  } catch {
    // localStorage 可能被禁用（隐私模式）。侧栏仍然要能用。
    return DEFAULT_WIDTH
  }
}

/**
 * 建立一个侧栏宽度控制器。
 *
 * @param {object} opts
 * @param {() => boolean} opts.visible 侧栏当前是否可见 —— 不可见时不该拖。
 * @param {() => number} opts.viewportWidth 视口宽度（用于按比例夹住上限）。
 */
export function useSidebarWidth({ visible = () => true, viewportWidth = () => 0 } = {}) {
  const width = ref(DEFAULT_WIDTH)

  /** 拖动过程中用临时宽度，松手才落库 —— 避免每一帧都写 localStorage。 */
  const dragging = ref(false)

  /**
   * 拖动中的临时宽度。
   *
   * 为什么要单独一个 ref：拖动时不该触发 watch 去写 localStorage
   * （一帧写一次，几十帧就是几十次 IO）。松手时才写。
   */
  const liveWidth = ref(0)

  /** 当前生效的宽度。 */
  const effective = computed(() => (dragging.value ? liveWidth.value : width.value))

  /** 写到 CSS 变量上。 */
  function applyToDom(v) {
    if (typeof document === 'undefined') return
    document.documentElement.style.setProperty('--sidebar-width', `${v}px`)
  }

  /**
   * 给 ``<html>`` 挂/摘「正在拖动」的标记。
   *
   * CSS 用它来关掉文本选择和鼠标手势变化。
   */
  function setDraggingClass(on) {
    if (typeof document === 'undefined') return
    document.documentElement.classList.toggle('is-resizing', on)
  }

  /** 存到 localStorage。 */
  function persist(v) {
    try {
      window.localStorage.setItem(STORAGE_KEY, String(v))
    } catch {
      /* storage may be blocked; resizing still works */
    }
  }

  /**
   * 上限再夹一次：不能把主对话区挤没。
   *
   * 视口越窄，允许的侧栏就越窄 —— 留至少 420px 给主区。
   */
  function maxForViewport() {
    const vw = viewportWidth()
    if (!vw) return MAX_WIDTH
    return Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, vw - 420))
  }

  /** 设置宽度（已夹过），并立即生效。 */
  function setWidth(next, { save = true } = {}) {
    const v = clampWidth(next)
    width.value = v
    applyToDom(v)
    if (save) persist(v)
    return v
  }

  // 初始值：从 localStorage 读，读不到用默认。
  onMounted(() => {
    setWidth(readStoredWidth(), { save: false })
  })

  // 视口变窄时把已存的宽度收回来。
  //
  // 不收的话：用户在宽屏拖到 500px，然后把窗口缩到 800px —— 侧栏还是
  // 500px，主区只剩 300px，完全没法用。宽度是**相对**屏幕的资源。
  watch(viewportWidth, () => {
    if (dragging.value) return
    const capped = clampWidth(Math.min(width.value, maxForViewport()))
    if (capped !== width.value) setWidth(capped)
  })

  // 视口宽度跟随 window resize。
  const vw = ref(typeof window !== 'undefined' ? window.innerWidth : 0)
  function onResize() {
    vw.value = window.innerWidth
  }
  onMounted(() => {
    window.addEventListener('resize', onResize)
  })
  onBeforeUnmount(() => {
    window.removeEventListener('resize', onResize)
  })

  /**
   * 开始拖动。
   *
   * @param {number} startX 鼠标按下时的 clientX
   */
  function startDrag(startX) {
    if (!visible()) return
    dragging.value = true
    liveWidth.value = width.value
    const originX = startX
    const originWidth = width.value

    // 拖动时禁止选中文本。
    //
    // 不禁的话, 鼠标一拖就把侧栏里的会话标题全选中了 —— 松手后是
    // 一片蓝, 还会挡住双击。user-select: none 加在 <html> 上,
    // 拖完再摘掉 (只加在被拖的那个元素上不够, 拖动会经过别的文字)。
    setDraggingClass(true)

    function onMove(e) {
      const clientX = e.touches ? e.touches[0].clientX : e.clientX
      // 往右拖 = 变宽。往左拖 = 变窄。
      let next = originWidth + (clientX - originX)
      next = Math.min(next, maxForViewport())
      liveWidth.value = clampWidth(next)
      applyToDom(liveWidth.value)
      // 拖动中**阻止默认行为**：不这样, 快速拖动会选中一片文本,
      // 而且 touchmove 在某些浏览器上会触发页面滚动。
      if (e.cancelable) e.preventDefault()
    }

    function onUp() {
      dragging.value = false
      setDraggingClass(false)
      // 用最终值覆盖已存的值。clampWidth 再夹一次：拖动过程中
      // maxForViewport 可能变过（窗口同时被拖窄了）。
      const final = clampWidth(Math.min(liveWidth.value, maxForViewport()))
      width.value = final
      liveWidth.value = 0
      applyToDom(final)
      persist(final)
      removeListeners()
    }

    function removeListeners() {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      window.removeEventListener('touchmove', onMove)
      window.removeEventListener('touchend', onUp)
      window.removeEventListener('touchcancel', onUp)
    }

    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
    window.addEventListener('touchmove', onMove, { passive: false })
    window.addEventListener('touchend', onUp)
    window.addEventListener('touchcancel', onUp)
  }

  return {
    width,
    effective,
    dragging,
    setWidth,
    startDrag,
    MIN_WIDTH,
    MAX_WIDTH,
    DEFAULT_WIDTH,
  }
}
