import { createApp } from 'vue'
import App from './App.vue'

// 顺序有讲究：
//   1. Element Plus 的组件级样式（按需引入时由插件自动注入，这里只补
//      基础变量和重置）
//   2. main.css —— 项目自己的布局与组件样式
//   3. element-theme.css —— 把 el-* 变量指向项目变量，必须最后加载
//      才能覆盖前两者
import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles/main.css'
import './styles/element-theme.css'

// 深色模式：Element Plus 靠 `html.dark` 这个类切换。
//
// 项目本身只有深色主题（main.css 的 :root 就是深色取值），没有亮色
// 版本，所以这里无条件挂上，不做跟随系统的判断 —— 做了反而会出现
// "el-* 组件变亮、项目面板还是深色" 的割裂。
document.documentElement.classList.add('dark')

createApp(App).mount('#app')
