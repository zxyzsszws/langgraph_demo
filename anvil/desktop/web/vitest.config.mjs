/**
 * Vitest config.
 *
 * Runs the frontend unit tests. Named `vitest.config.mjs` (not part of
 * vue.config.js) because vue-cli drives webpack while vitest drives Vite --
 * mixing the two configs makes both fragile.
 */
import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'

const publicDir = fileURLToPath(new URL('./public', import.meta.url))

export default defineConfig({
  plugins: [
    vue(),
    /**
     * 必须给 vitest 也配上按需引入。
     *
     * `vue.config.js` 里的插件只作用于 **webpack 构建**，而测试跑在 Vite
     * 上，两条链路完全独立。不配的话模板里的 `<el-button>` 不会被注册，
     * 测试里会疯狂报 `Failed to resolve component`，而且组件不被渲染 ——
     * 断言自然全部落空。
     *
     * 这个坑很隐蔽：构建是通过的，只有测试里坏。
     */
    Components({
      resolvers: [ElementPlusResolver()],
      // 测试不需要类型声明文件
      dts: false,
    }),
    {
      /**
       * Map `/static/...` URLs onto `public/`.
       *
       * The app is served from `/` with assets under `/static/` (see
       * vue.config.js `publicPath`), so components reference images by
       * absolute URL: `/static/img/logo-light.png`.
       *
       * Vite sees `/static/...` in an `<img src>` inside a `.vue` file and
       * tries to resolve it as a **module**, which fails -- the path is a URL,
       * not an import. In the real app webpack copies `public/**` verbatim so
       * nothing needs resolving. This plugin reproduces that: serve the file
       * from `public/` under the `/static/` prefix.
       *
       * Without it, every component test that touches an image fails at
       * transform time, before any assertion runs.
       */
      name: 'static-public-assets',
      configureServer(server) {
        server.middlewares.use((req, _res, next) => {
          const url = req.url || ''
          if (url.startsWith('/static/')) {
            req.url = url.replace('/static/', '/')
          }
          next()
        })
      },
      resolveId(id) {
        // Only bare URL-style refs; real imports keep their own resolution
        if (!id.startsWith('/static/')) return null
        return `${publicDir}${id.replace('/static', '')}`
      },
      load(id) {
        if (!id.startsWith(publicDir)) return null
        // Return the *URL*, not the file. Vue binds `<img src>` through this
        // module value, and the tests assert on the URL the browser would
        // fetch ("is it the light logo?"). Returning an empty string would
        // make every such assertion fail for the wrong reason.
        //
        // Pixel content is checked separately by tests/test_anvil_desktop.py,
        // which reads the real PNGs.
        const url = `/static/${id.slice(publicDir.length).replace(/^[\/]/, '')}`
        return `export default ${JSON.stringify(url)}`
      },
    },
  ],
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.js'],
    globals: true,

    /*
     * 过滤 Element Plus `el-select` 在 jsdom 下的递归更新伪影。
     * 详见 `tests/setup.js` 里的说明。
     */
    setupFiles: ['./tests/setup.js'],

    /*
     * 单个用例 10s，比 Vitest 默认的 5s 宽。
     *
     * 有几个用例会完整挂载整个 `App`（包含全部 Element Plus 组件、
     * 多个抽屉/对话框），单次就要 2-5 秒。这是它们**本身的**代价，
     * 不是 bug —— 但 5s 的默认值下，机器稍忙或前面跑的用例稍多就会
     * 翻红，报的还是 "Test timed out" 而不是真的断言失败。
     *
     * 放宽到 10s 而不是拆测试：拆开也得付同样的挂载开销，只是把
     * 时间摊到多个用例上，反而更慢。真正变慢的话 10s 也拦得住。
     */
    testTimeout: 10000,

    server: {
      deps: {
        /**
         * 把 Element Plus 交给 Vite 处理，而不是丢给 Node。
         *
         * 按需引入插件会在组件旁边注入 `import 'element-plus/theme-chalk/
         * base.css'`。如果不 inline，Node 会直接去 require 这个 `.css`，
         * 报 `Unknown file extension ".css"` —— 整个测试文件连收集都过不去。
         */
        inline: ['element-plus'],
      },
    },
  },
})
