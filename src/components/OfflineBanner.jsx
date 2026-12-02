import { useLive } from '../hooks/useLive'
import { useNow } from '../hooks/useNow'
import { useOnlineStatus } from '../hooks/useOnlineStatus'
import { ageLabel, timeLabel } from '../lib/format'

export default function OfflineBanner() {
  const online = useOnlineStatus()
  const now = useNow()
  const { connection, lastUpdated, reconnect } = useLive()
  const reconnecting = online && connection === 'reconnecting'
  if (online && !reconnecting) return null

  const stamp = lastUpdated ? timeLabel(lastUpdated) : null
  const age = lastUpdated ? ageLabel(lastUpdated, now) : null
  return (
    <div className={`offline-banner ${online ? 'is-reconnecting' : 'is-offline'}`} role="status" aria-live="polite">
      <span className="offline-dot" aria-hidden="true" />
      <span>
        {online ? 'Reconnecting' : 'Offline'}
        {stamp
          ? ` · cached readings from ${stamp} (${age}) — not live`
          : ' · no cached readings yet'}
      </span>
      {online && (
        <button type="button" className="offline-retry" onClick={reconnect}>
          Retry
        </button>
      )}
    </div>
  )
}
