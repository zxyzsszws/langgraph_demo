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

const publicDir = fileURLToPath(new URL('./public', import.meta.url))

export default defineConfig({
  plugins: [
    vue(),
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
  },
})
