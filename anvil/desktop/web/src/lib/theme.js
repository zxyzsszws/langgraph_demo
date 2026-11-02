/**
 * 主题切换。
 *
 * 主题只做一件事：在 `<html>` 上写 `data-theme`，顺带同步 `.dark` 类。
 * 真正的配色全在 `styles/themes.css` 里，Element 的变量也跟着指过去，
 * 所以这里不需要知道任何颜色值。
 *
 * 为什么还要 `.dark` 类
 * =====================
 *
 * Element Plus 的 `dark/css-vars.css` 是靠 `html.dark` 生效的。项目里
 * 所有主题（含浅色）都用了 `el-*` 组件，而且我们自己覆盖了它的取值，
 * 所以这个类**始终**要挂着 —— 去掉它 Element 会退回一套完全不同的
 * 浅色变量，反而更难覆盖。
 *
 * 换句话说：`.dark` 对 Element 是"启用深色变量体系"，对我们是"配色由
 * 自己的 data-theme 决定"。两者不矛盾，因为我们的覆盖优先级更高。
 *
 * 持久化
 * ======
 *
 * 写 localStorage。读的时候要防住 localStorage 被禁用（隐私模式、
 * 某些嵌入式浏览器），否则一个 SecurityError 就让整个应用起不来。
 */

/** 可选主题。`dark` 是默认值，`:root` 就已经是它的取值。 */
export const THEMES = [
  { id: 'dark', label: '深色', hint: '中性冷灰，默认', bg: '#0f1115' },
  { id: 'light', label: '浅色', hint: '白底深字，白天用', bg: '#f7f8fa' },
  { id: 'sepia', label: '暖色', hint: '米黄底，低蓝光', bg: '#f4ecd8' },
  { id: 'contrast', label: '高对比', hint: '纯黑纯白，无障碍', bg: '#000000' },
]

const DEFAULT_THEME = 'dark'
const STORAGE_KEY = 'anvil.theme'

const VALID = new Set(THEMES.map((t) => t.id))

/** 当前主题（模块级，供非响应式场景读）。 */
let current = DEFAULT_THEME

/** localStorage 包装 —— 坏掉不该让应用起不来。 */
function readStored() {
  try {
    return localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

function writeStored(theme) {
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    /* 存不了就算了，刷新后回到默认主题，不影响功能 */
  }
}

/**
 * 把主题应用到 `<html>`。
 *
 * @param {string} theme 主题 id，未知值退回默认
 * @returns {string} 实际生效的主题 id
 */
export function applyTheme(theme) {
  const next = VALID.has(theme) ? theme : DEFAULT_THEME
  const root = document.documentElement
  root.setAttribute('data-theme', next)
  // Element 的变量体系始终走 dark，配色由 data-theme 决定
  root.classList.add('dark')

  /*
   * 跟 index.html 里的内联脚本同步两件事：
   *   1. 根元素背景色
   *   2. <meta name="theme-color">
   *
   * 内联脚本只能在首帧前跑一次（那时模块还没加载），切主题时得由
   * 这里接手。不清掉 inline style 的话，浅色主题下 <html> 仍然是
   * 深色底 —— 页面本身看不见（body 盖住了），但滚动回弹、地址栏、
   * 打印预览都会露出那块深色。
   */
  const bg = THEMES.find((t) => t.id === next)?.bg
  if (bg) {
    root.style.background = bg
    const meta = document.querySelector('meta[name="theme-color"]')
    if (meta) meta.setAttribute('content', bg)
  }

  current = next
  return next
}

/** 读初始主题并应用。启动时调用一次。 */
export function initTheme() {
  return applyTheme(readStored() || DEFAULT_THEME)
}

/** 切换主题并持久化。 */
export function setTheme(theme) {
  const applied = applyTheme(theme)
  writeStored(applied)
  return applied
}

/** 当前主题 id。 */
export function getTheme() {
  return current
}
