/**
 * 右侧面板（抽屉）的宽度持久化。
 *
 * 为什么 Element 的 ``resizable`` 不够
 * ==================================
 *
 * ``el-drawer`` 自带 ``resizable`` —— 拖动条（``.el-drawer__dragger``）
 * 是 Element 自己渲染的，RTL 方向的定位也是对的（``left: 0``）。
 *
 * 所以**拖动本身不用写**。但 Element 有两个缺口：
 *
 * 1. **宽度不持久化** —— 每次打开都是默认的 440px。用户拖到 600px
 *    用了一下午, 下次打开又变回 440px, 等于没拖。
 *
 * 2. **没有边界上限** —— Element 的 ``useResizable`` 把宽度夹在
 *    ``[4, 视口宽度]`` 之间。4px 是荒谬的下限（面板只剩一条缝），
 *    视口宽度是荒谬的上限（主对话区被挤没）。
 *
 * 这个模块负责补上这两点：存宽度、夹宽度。
 *
 * 宽度从哪来
 * ==========
 *
 * Element 的 ``resize`` 事件会带上新的尺寸（像素数）。直接存它，
 * 但**存之前要夹** —— Element 夹过的值可能是 4px 那种离谱值。
 *
 * 边界
 * ====
 *
 * - 太窄：面板里的报告/对话没法看
 * - 太宽：主对话区没地方写字
 *
 * 上限还要按视口夹：至少给主区留 420px。
 */

/** 最小宽度。 */
export const MIN_PANEL_WIDTH = 320
/** 最大宽度（视口够宽时的硬上限）。 */
export const MAX_PANEL_WIDTH = 720
/** 主对话区至少要留这么宽。 */
export const MAIN_MIN_WIDTH = 420

const STORAGE_PREFIX = 'anvil.panelWidth.'

/**
 * 把宽度夹到合法区间。
 *
 * 坏值回 fallback（而不是最小宽度）—— 跟左侧栏同一个道理：
 * ``Number(null)`` 是 0，会被当成"合法但极小"的值。
 *
 * 但**越界的数字不是坏值**。拖动时会算出越界的中间值 —— 从 600px
 * 往右拖 400px, 中间值是 200。当成坏值处理的话, 面板会弹回默认
 * 宽度 (440px) —— 拖到底反而变窄了, 完全是反的。
 *
 * 所以只有 null / undefined / 空串 / NaN / Infinity 才算坏值;
 * 别的数字（哪怕是 0 或负数）都按越界夹。
 */
export function clampPanelWidth(value, fallback = 440) {
  if (value === null || value === undefined || value === '') return fallback
  const n = Number(value)
  if (!Number.isFinite(n)) return fallback
  return Math.min(MAX_PANEL_WIDTH, Math.max(MIN_PANEL_WIDTH, Math.round(n)))
}

/** 上限：按视口夹，至少给主区留 420px。 */
export function maxPanelWidth(viewportWidth, fallback = MAX_PANEL_WIDTH) {
  const vw = Number(viewportWidth)
  if (!Number.isFinite(vw) || vw <= 0) return fallback
  return Math.min(fallback, Math.max(MIN_PANEL_WIDTH, vw - MAIN_MIN_WIDTH))
}

/**
 * 读回存过的宽度。
 *
 * 读不到 / 值坏了 → 用 fallback。
 */
export function readPanelWidth(key, fallback = 440) {
  try {
    const raw = window.localStorage.getItem(STORAGE_PREFIX + key)
    if (raw === null) return fallback
    return clampPanelWidth(raw, fallback)
  } catch {
    // localStorage 可能被禁用（隐私模式）。面板仍然要能用。
    return fallback
  }
}

/** 存宽度。 */
export function savePanelWidth(key, value) {
  try {
    window.localStorage.setItem(STORAGE_PREFIX + key, String(value))
  } catch {
    /* storage may be blocked; resizing still works */
  }
}
