const PREFIX = 'aqi:cache:v2:'

/** Persist a small JSON snapshot so the installed app still has content offline. */
export function writeCache(key, value) {
  try {
    localStorage.setItem(`${PREFIX}${key}`, JSON.stringify({ savedAt: Date.now(), value }))
  } catch {
    // Private mode / quota exhausted: offline cache is a bonus, never a blocker.
  }
}

/** Read a cached value. Returns null when absent or unreadable. */
export function readCache(key) {
  try {
    const raw = localStorage.getItem(`${PREFIX}${key}`)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return null
    return parsed
  } catch {
    return null
  }
}

export function readCachedValue(key) {
  return readCache(key)?.value ?? null
}

export function cacheSavedAt(key) {
  return readCache(key)?.savedAt ?? null
}

/** Remove all data cached by the app (used on sign-out). */
export function clearAppCache() {
  try {
    const keys = []
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index)
      if (key && key.startsWith(PREFIX)) keys.push(key)
    }
    keys.forEach((key) => localStorage.removeItem(key))
  } catch {
    // Ignore storage failures.
  }
}
