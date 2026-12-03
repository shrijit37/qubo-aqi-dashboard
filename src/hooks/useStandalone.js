import { useEffect, useState } from 'react'

function detectStandalone() {
  if (typeof window === 'undefined') return false
  return (
    window.matchMedia?.('(display-mode: standalone)').matches ||
    window.navigator.standalone === true
  )
}

/** True when the app is running as an installed PWA rather than a browser tab. */
export function useStandalone() {
  const [standalone, setStandalone] = useState(detectStandalone)

  useEffect(() => {
    const query = window.matchMedia?.('(display-mode: standalone)')
    if (!query) return undefined
    const update = () => setStandalone(detectStandalone())
    query.addEventListener?.('change', update)
    window.addEventListener('appinstalled', update)
    return () => {
      query.removeEventListener?.('change', update)
      window.removeEventListener('appinstalled', update)
    }
  }, [])

  return standalone
}
