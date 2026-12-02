import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import { execFileSync } from 'node:child_process'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

function walk(directory) {
  return readdirSync(directory).flatMap((entry) => {
    const path = join(directory, entry)
    return statSync(path).isDirectory() ? walk(path) : [path]
  })
}

/**
 * Inject the build hash and the complete hashed asset list into the service
 * worker. This keeps the precache in sync with Vite's output instead of
 * relying on a hand-maintained shell list.
 */
function pwaServiceWorker() {
  return {
    name: 'aqi-service-worker',
    apply: 'build',
    // writeBundle runs after Vite has emitted index.html and the hashed assets;
    // closeBundle can fire before those files exist in newer Vite versions.
    writeBundle() {
      const dist = resolve('dist')
      const files = walk(dist)
        .map((file) => `/${relative(dist, file).split('\\').join('/')}`)
        .filter((file) => file !== '/sw.js' && !file.endsWith('.map'))
      const unique = [...new Set(['/', ...files])]
      const digest = createHash('sha256')
      for (const url of unique) {
        const path = url === '/' ? join(dist, 'index.html') : join(dist, url.slice(1))
        digest.update(url).update(readFileSync(path))
      }
      const hash = digest.digest('hex').slice(0, 12)
      const template = readFileSync(join(dist, 'sw.js'), 'utf8')
      const output = template
        .replaceAll('__BUILD_HASH__', hash)
        .replace('__PRECACHE_MANIFEST__', JSON.stringify(unique))
      writeFileSync(join(dist, 'sw.js'), output)
    },
  }
}

const appCommit = process.env.APP_COMMIT || process.env.GITHUB_SHA || process.env.VERCEL_GIT_COMMIT_SHA
  || process.env.SOURCE_COMMIT || process.env.GIT_COMMIT || (() => {
  try {
    return execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim()
  } catch {
    return 'unknown'
  }
})()

const buildBranch = process.env.COOLIFY_BRANCH || process.env.GITHUB_REF_NAME || ''
// Coolify exposes COOLIFY_BRANCH during builds; the staging app tracks this
// branch. An explicit APP_ENV always wins for other deployment setups.
const appEnv = process.env.APP_ENV || (buildBranch === 'pwa-hardening' ? 'staging' : 'production')

export default defineConfig({
  define: {
    __APP_COMMIT__: JSON.stringify(appCommit),
    __APP_ENV__: JSON.stringify(appEnv),
  },
  plugins: [react(), pwaServiceWorker()],
  base: '/',
  build: {
    outDir: 'dist',
    assetsDir: 'assets',
  },
})
