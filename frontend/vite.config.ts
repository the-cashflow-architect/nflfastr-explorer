import { createHash } from 'node:crypto'
import { copyFileSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

/**
 * What the saved cache is valid for: this exact API contract.
 *
 * Saved answers outlive deploys — three weeks on the website, and across App
 * Store updates in the app — and new code handed an answer of the old shape can
 * throw on its first render. So the persister's buster is a short hash of
 * openapi.json, the contract the client's types are generated from (`npm run
 * gen:api`): saved figures are dropped exactly when the API's shape changes,
 * without anyone having to remember to bump a version by hand.
 * scripts/build-seed-cache.mjs computes the same hash for the bundled
 * snapshot, and review:seed fails if the two ever disagree.
 */
const cacheBuster = createHash('sha256')
  .update(readFileSync(new URL('./openapi.json', import.meta.url)))
  .digest('hex')
  .slice(0, 12)

/**
 * A second copy of the app shell, named 404.html.
 *
 * Every page here has a permanent address, but the host only has a file for
 * `/`. Without a rewrite rule on the host, a shared link to /players/… finds no
 * file and gets a bare "Not Found". A static host that serves 404.html for a
 * missing path hands the visitor the app instead, and the router renders the
 * address they asked for. It is the fallback, not the fix: the response still
 * carries a 404 status until the host rewrites unknown paths to /index.html.
 */
function notFoundIsTheApp(): Plugin {
  let outDir = 'dist'
  return {
    name: 'not-found-is-the-app',
    apply: 'build',
    configResolved(config) {
      outDir = config.build.outDir
    },
    closeBundle() {
      copyFileSync(join(outDir, 'index.html'), join(outDir, '404.html'))
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss(), notFoundIsTheApp()],
  define: { __CACHE_BUSTER__: JSON.stringify(cacheBuster) },
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
