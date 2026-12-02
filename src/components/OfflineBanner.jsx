import { useLive } from '../hooks/useLive'
import { useOnlineStatus } from '../hooks/useOnlineStatus'
import { timeLabel } from '../lib/format'

export default function OfflineBanner() {
  const online = useOnlineStatus()
  const { connection, lastUpdated, reconnect } = useLive()
  const reconnecting = online && connection === 'reconnecting'
  if (online && !reconnecting) return null

  const stamp = lastUpdated ? timeLabel(lastUpdated) : null
  return (
    <div className={`offline-banner ${online ? 'is-reconnecting' : 'is-offline'}`} role="status">
      <span className="offline-dot" aria-hidden="true" />
      <span>
        {online ? 'Reconnecting' : 'Offline'}
        {stamp ? ` · showing readings from ${stamp}` : ' · waiting for a connection'}
      </span>
      {online && (
        <button type="button" className="offline-retry" onClick={reconnect}>
          Retry
        </button>
      )}
    </div>
  )
}
