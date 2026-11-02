import { createApp } from 'vue'
import App from './App.vue'
import { initTheme } from './lib/theme'

// 顺序有讲究：
//   1. Element Plus 的组件级样式（按需引入时由插件自动注入，这里只补
//      基础变量和重置）
//   2. themes.css —— 主题变量（--bg / --panel / --accent …）
//   3. main.css —— 项目自己的布局与组件样式，全部引用上面的变量
//   4. element-theme.css —— 把 el-* 变量指向项目变量，必须最后加载
//      才能覆盖前两者
import 'element-plus/theme-chalk/dark/css-vars.css'
/*
 * MessageBox 的样式必须手动引入。
 *
 * 按需引入插件（unplugin-vue-components）只能处理**模板里出现的标签**。
 * ElMessageBox 是函数式 API，调用方式是 ``ElMessageBox.confirm(...)``，
 * 从不出现在模板里，插件看不到它 —— 组件 JS 被 auto-import 带进来了，
 * 但对应的 CSS 没有被注入。
 *
 * 后果是弹窗能弹出、文字也在，但完全没有样式：没有背景色（文字直接
 * 压在遮罩上）、没有宽度限制（实测占满 1400px 整个视口宽度）、没有
 * 圆角和内边距。看起来就像“渲染坏了”。
 */
import 'element-plus/es/components/message-box/style/css'
import './styles/themes.css'
import './styles/main.css'
import './styles/element-theme.css'

// 在挂载**之前**应用主题。
//
// 放这里是刻意的：initTheme 会同步读 localStorage 并写 data-theme，
// 如果放到 onMounted 里，首帧会先用默认主题渲染一遍再跳变 —— 深色
// 主题切浅色时能看到明显的闪白。样式计算阶段就定好就没有这个窗口。
initTheme()

createApp(App).mount('#app')
