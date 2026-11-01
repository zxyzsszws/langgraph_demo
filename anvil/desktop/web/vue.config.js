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

module.exports = {
  publicPath: '/static/',
  outputDir: path.resolve(__dirname, '../static'),
  // 产物要提交进仓库，不能每次构建都清空目录（会删掉 vendor 之外的手工文件）
  indexPath: 'index.html',
  productionSourceMap: false,
  filenameHashing: true,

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
