import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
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
    closeBundle() {
      const dist = resolve('dist')
      const files = walk(dist)
        .map((file) => `/${relative(dist, file).split('\\').join('/')}`)
        .filter((file) => file !== '/sw.js' && !file.endsWith('.map'))
      const unique = [...new Set(['/', ...files])]
      const index = readFileSync(join(dist, 'index.html'))
      const hash = createHash('sha256')
        .update(index)
        .update(unique.join('\n'))
        .digest('hex')
        .slice(0, 12)
      const template = readFileSync(join(dist, 'sw.js'), 'utf8')
      const output = template
        .replaceAll('__BUILD_HASH__', hash)
        .replace('__PRECACHE_MANIFEST__', JSON.stringify(unique))
      writeFileSync(join(dist, 'sw.js'), output)
    },
  }
}

export default defineConfig({
  plugins: [react(), pwaServiceWorker()],
  base: '/',
  build: {
    outDir: 'dist',
    assetsDir: 'assets',
  },
})
