/**
 * vue-cli 配置。
 *
 * 两个关键点：
 *
 * 1. **产物直接输出到 `../static/`** —— Python 服务按固定路径找
 *    `anvil/desktop/static/index.html`。产物落到默认的 `dist/` 就得再
 *    拷一次，多一步容易忘记。
 *
 * 2. **`publicPath: '/static/'`** —— 页面由 FastAPI 在 `/` 返回，
 *    资源挂在 `/static`。两个路径不同层级，所以**必须用绝对前缀**：
 *    相对路径 `./js/x.js` 会解析成 `/js/x.js`，直接 404（实测踩过）。
 */
const path = require('path')

// ---------------------------------------------------------------- Element Plus
//
// **按需引入**，不是全量。全量 `element-plus/dist/index.full.min.mjs` 是
// 893KB，加 CSS 353KB —— 压缩前 1.2MB。而这个项目的构建产物**要提交进
// 仓库**（clone 下来不装 node 也能 `python -m anvil server`），体积是
// 实实在在的仓库负担。
//
// 按需后只打进实际用到的组件。代价是构建期多两个插件，但产物小一个量级。
const Components = require('unplugin-vue-components/webpack')
const AutoImport = require('unplugin-auto-import/webpack')
const { ElementPlusResolver } = require('unplugin-vue-components/resolvers')

module.exports = {
  publicPath: '/static/',
  outputDir: path.resolve(__dirname, '../static'),
  // 产物要提交进仓库，不能每次构建都清空目录（会删掉 vendor 之外的手工文件）
  indexPath: 'index.html',
  productionSourceMap: false,
  filenameHashing: true,

  configureWebpack: {
    plugins: [
      // 模板里直接写 <el-button> 即可，不用 import —— 插件负责引入与注册。
      Components({ resolvers: [ElementPlusResolver()] }),
      // `ElMessage` / `ElMessageBox` 这类**函数式** API 不是组件，模板
      // 自动引入管不到，得靠 auto-import。
      AutoImport({ resolvers: [ElementPlusResolver()] }),
    ],
  },

  chainWebpack: (config) => {
    config.plugin('html').tap((args) => {
      args[0].template = path.resolve(__dirname, 'public/index.html')
      args[0].minify = {
        collapseWhitespace: true,
        removeComments: false,
      }
      return args
    })
  },
}
