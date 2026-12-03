import { useEffect, useRef, useState } from 'react'

export default function PwaUpdate() {
  const [waiting, setWaiting] = useState(null)
  const [dismissedWorker, setDismissedWorker] = useState(null)
  const reloading = useRef(false)

  useEffect(() => {
    if (!import.meta.env.PROD || !('serviceWorker' in navigator)) return undefined
    let disposed = false
    let cleanup = () => {}

    const register = async () => {
      const registration = await navigator.serviceWorker.register('/sw.js')
      if (disposed) return

      const offer = (worker) => {
        if (!worker || !navigator.serviceWorker.controller) return
        // Only suppress the toast for the worker the user dismissed; a newer
        // waiting worker becomes a fresh offer.
        setDismissedWorker((current) => (current === worker ? current : null))
        setWaiting(worker)
      }
      offer(registration.waiting)
      registration.addEventListener('updatefound', () => {
        const worker = registration.installing
        if (!worker) return
        worker.addEventListener('statechange', () => {
          if (worker.state === 'installed') offer(worker)
        })
      })

      const onControllerChange = () => {
        if (reloading.current) window.location.reload()
      }
      navigator.serviceWorker.addEventListener('controllerchange', onControllerChange)

      const checkForUpdate = () => {
        if (document.visibilityState === 'visible') {
          registration.update().catch(() => {})
        }
      }
      document.addEventListener('visibilitychange', checkForUpdate)
      const timer = window.setInterval(checkForUpdate, 60 * 60 * 1000)

      cleanup = () => {
        navigator.serviceWorker.removeEventListener('controllerchange', onControllerChange)
        document.removeEventListener('visibilitychange', checkForUpdate)
        window.clearInterval(timer)
      }
    }

    register().catch(() => {})
    return () => {
      disposed = true
      cleanup()
    }
  }, [])

  if (!waiting || dismissedWorker === waiting) return null

  const applyUpdate = () => {
    reloading.current = true
    waiting.postMessage({ type: 'SKIP_WAITING' })
  }

  return (
    <div className="update-toast" role="status" aria-live="polite">
      <div className="update-toast__copy">
        <b>New version available</b>
        <span>Reload to get the latest app shell.</span>
      </div>
      <div className="update-toast__actions">
        <button type="button" className="update-later" onClick={() => setDismissedWorker(waiting)}>
          Later
        </button>
        <button type="button" className="update-now" onClick={applyUpdate}>
          Reload
        </button>
      </div>
    </div>
  )
}
