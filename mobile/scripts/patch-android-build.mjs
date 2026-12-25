// React Native's Gradle plugin only detects x86_64 Linux when picking the
// prebuilt hermesc binary. On ARM64 Linux hosts (e.g. Ampere/Graviton builders
// with x86_64 user-mode emulation) the generated build.gradle needs an explicit
// `%OS-BIN%` replacement. Run automatically after `expo prebuild`.
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const gradleFile = join(root, 'android', 'app', 'build.gradle')
if (!existsSync(gradleFile)) process.exit(0)

if (process.platform === 'linux' && process.arch !== 'x64') {
  const source = readFileSync(gradleFile, 'utf8')
  const patched = source.replace('/hermesc/%OS-BIN%/hermesc', '/hermesc/linux64-bin/hermesc')
  if (patched !== source) {
    writeFileSync(gradleFile, patched)
    console.log('Patched hermesCommand for non-x64 Linux host')
  }
}
