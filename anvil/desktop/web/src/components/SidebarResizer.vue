<template>
  <!--
    拖动条。

    它**绝对定位在侧栏的右边框上**，自己不占布局宽度。

    为什么不用带宽度的那种把手
    ========================

    那种把手是内容流里的一个盒子（宽 4-8px），放在侧栏和主区之间，
    侧栏和主区之间就多出一段空隙。而本项目里那条分隔线是
    `#sidebar` 的 border-right —— 再加一条边就变成"一个 box 套了
    两个边框"（frontend.md 里记过这个坑）。

    绝对定位到边框上：把手不占位，分隔线还是原来那一条。

    为什么用 role="separator"
    ========================

    它**确实是**一个分隔符（把侧栏和主区分开的两块区域之间的可拖动
    分隔条）。写成 separator 并给出 aria-valuenow / aria-valuemin /
    aria-valuemax，读屏软件会把它报成"分隔条，可以调整大小"，
    而不是"一个没名字的按钮"。

    键盘能调吗
    ==========

    能。左右方向键每次 16px（Shift 加速到 64px），Home/End 到最小/最大。
    这不是为了好看 —— 纯鼠标拖动对**键盘用户和运动障碍用户**等于
    没有这个功能。
  -->
  <div
    class="sidebar-resizer"
    role="separator"
    aria-orientation="vertical"
    :aria-label="label"
    :aria-valuenow="Math.round(effectiveWidth)"
    :aria-valuemin="minWidth"
    :aria-valuemax="maxWidth"
    tabindex="0"
    @mousedown="onMouseDown"
    @touchstart="onTouchStart"
    @dblclick="onDoubleClick"
    @keydown="onKeyDown"
  ></div>
</template>

<script setup>
import { computed } from 'vue'
import { clampWidth } from '../composables/useSidebarWidth'

const props = defineProps({
  /** 当前生效的宽度（拖动中是临时值）。 */
  effectiveWidth: { type: Number, required: true },
  minWidth: { type: Number, default: 180 },
  maxWidth: { type: Number, default: 520 },
  label: { type: String, default: '调整侧栏宽度' },
  /** 是否允许拖动 —— 侧栏隐藏时不该能拖。 */
  enabled: { type: Boolean, default: true },
})

const emit = defineEmits(['start-drag', 'set-width', 'reset'])

/** 方向键的一次步长。 */
const STEP = 16
/** Shift 加速步长。 */
const STEP_LARGE = 64

function onMouseDown(e) {
  if (!props.enabled) return
  // 只认左键。中键/右键点上来拖动会变成"打开菜单然后乱拖"。
  if (e.button !== 0) return
  // 阻止默认行为：否则在某些浏览器里会触发文本选择，拖动时整页变蓝。
  e.preventDefault()
  emit('start-drag', e.clientX)
}

function onTouchStart(e) {
  if (!props.enabled) return
  if (!e.touches || !e.touches.length) return
  e.preventDefault()
  emit('start-drag', e.touches[0].clientX)
}

/**
 * 双击回到默认宽度。
 *
 * 拖过头之后最直接的"反悔"方式 —— 不必先猜现在是多少再算差多少。
 */
function onDoubleClick() {
  if (!props.enabled) return
  emit('reset')
}

function onKeyDown(e) {
  if (!props.enabled) return
  const step = e.shiftKey ? STEP_LARGE : STEP
  const cur = props.effectiveWidth

  switch (e.key) {
    case 'ArrowLeft':
      e.preventDefault()
      emit('set-width', clampWidth(cur - step))
      break
    case 'ArrowRight':
      e.preventDefault()
      emit('set-width', clampWidth(cur + step))
      break
    case 'Home':
      e.preventDefault()
      emit('set-width', props.minWidth)
      break
    case 'End':
      e.preventDefault()
      emit('set-width', props.maxWidth)
      break
    default:
      break
  }
}
</script>

<style scoped>
/*
  把手本体：只有 4px 宽，但它**骑在**边框上。
  位置用 right: -2px 让它跨过 border-right（1px）居中。

  z-index 要高于侧栏内容 —— 否则会被 .side-head / #ws-section 的背景盖住,
  拖不到。
*/
.sidebar-resizer {
  position: absolute;
  top: 0;
  right: -2px;
  width: 4px;
  height: 100%;
  cursor: col-resize;
  z-index: 5;
  background: transparent;
  /* 触摸也要能抓到：没有它手机上根本抓不到这 4px */
  touch-action: none;
}

/*
  悬停/聚焦时高亮。

  用伪元素画线而不是给元素本身上背景色：元素只有 4px, 背景色会变成
  一条很窄的色带, 跟侧栏的 1px 边框对不齐。

  线的位置要**盖在边框上**：把手跨过 border-right 居中, 所以线要往左
  偏 1px, 让它看起来是「边框变亮了」而不是「旁边多了一条线」。
*/
.sidebar-resizer::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 1px;
  width: 2px;
  background: transparent;
  transition: background-color 0.12s ease;
}

.sidebar-resizer:hover::after,
.sidebar-resizer:focus-visible::after {
  background: var(--accent);
}

/* 键盘聚焦时的轮廓要看得见 */
.sidebar-resizer:focus-visible {
  outline: none;
}
</style>
