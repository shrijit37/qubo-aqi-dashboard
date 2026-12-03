import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { getGeocode, saveLocation } from '../lib/api'
import { useOnlineStatus } from '../hooks/useOnlineStatus'

export default function LocationModal({ open, onClose, place, onSaved }) {
  const online = useOnlineStatus()
  const [q, setQ] = useState('')
  const [lat, setLat] = useState('')
  const [lon, setLon] = useState('')
  const [label, setLabel] = useState('')
  const [hint, setHint] = useState('Coordinates are stored in your own database and never shared.')
  const [results, setResults] = useState([])
  const [showResults, setShowResults] = useState(false)

  useEffect(() => {
    if (open && place) {
      setLat(String(place.latitude))
      setLon(String(place.longitude))
      setLabel(place.name || '')
    }
  }, [open, place])

  useEffect(() => {
    if (!open) return undefined
    const onKey = (event) => { if (event.key === 'Escape') onClose() }
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    return () => {
      document.body.style.overflow = previousOverflow
      document.removeEventListener('keydown', onKey)
    }
  }, [open, onClose])

  if (!open) return null

  const useGps = () => {
    if (!online) {
      setHint('You are offline. Reconnect to use GPS and save a location.')
      return
    }
    if (!navigator.geolocation) {
      setHint('Geolocation is not available in this browser.')
      return
    }
    setHint('Requesting your exact location…')
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLat(pos.coords.latitude.toFixed(6))
        setLon(pos.coords.longitude.toFixed(6))
        if (!label) setLabel('My location')
        setHint(`GPS fix acquired (±${Math.round(pos.coords.accuracy)} m). Click Save location.`)
      },
      (error) => setHint(`Location denied or unavailable: ${error.message}`),
      { enableHighAccuracy: true, timeout: 15_000, maximumAge: 0 }
    )
  }

  const search = async () => {
    if (!online) {
      setHint('You are offline. Reconnect to search for a place.')
      return
    }
    if (!q.trim()) return
    setHint('Searching…')
    try {
      const data = await getGeocode(q.trim())
      setResults(data.results || [])
      setShowResults(true)
      setHint(data.results?.length ? 'Select a place below.' : 'Try a different search.')
    } catch (error) {
      setHint(`Search failed: ${error.message}`)
    }
  }

  const save = async () => {
    if (!online) {
      setHint('You are offline. Reconnect before saving this location.')
      return
    }
    const latitude = Number(lat)
    const longitude = Number(lon)
    if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) {
      setHint('Enter valid coordinates or use GPS/search.')
      return
    }
    setHint('Saving and fetching outdoor data…')
    try {
      await saveLocation(label.trim() || 'My location', latitude, longitude)
      onClose()
      onSaved()
    } catch (error) {
      setHint(`Could not save: ${error.message}`)
    }
  }

  // Render at the document root: the animated .app-main has a transform, which
  // would otherwise become the containing block for this fixed-position dialog
  // and push it far below the viewport (leaving only the dark backdrop visible).
  return createPortal(
    <div className="modal-bg open" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="location-title">
        <div className="modal-head">
          <div>
            <h3 id="location-title">Set your location</h3>
            <p>We use exact coordinates to fetch outdoor air quality. Use GPS for a pinpoint fix, or search for a place.</p>
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close location dialog">×</button>
        </div>
        {!online && (
          <div className="offline-note" role="status">
            You are offline. Searching and saving resume when the connection returns.
          </div>
        )}
        <button type="button" className="btn primary wide" onClick={useGps} disabled={!online}>Use my exact location (GPS)</button>

        <div className="divider"><span>OR SEARCH</span></div>
        <div className="field">
          <label htmlFor="q">Place name</label>
          <input
            id="q"
            className="input"
            value={q}
            placeholder="e.g. Indiranagar, Bengaluru"
            onChange={(event) => setQ(event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') search() }}
            enterKeyHint="search"
          />
        </div>
        <button type="button" className="btn wide" onClick={search} disabled={!online}>Search places</button>

        {showResults && (
          <div className="results">
            {results.length
              ? results.map((r) => {
                const name = `${r.name || ''}${r.country ? `, ${r.country}` : ''}`
                return (
                  <div
                    key={`${r.name}-${r.latitude}-${r.longitude}`}
                    className="result"
                    onClick={() => {
                      setLat(String(r.latitude))
                      setLon(String(r.longitude))
                      setLabel(name)
                      setShowResults(false)
                      setHint('Place selected. Click Save location.')
                    }}
                  >
                    <span>
                      {r.name}{r.admin1 ? `, ${r.admin1}` : ''}
                      <br /><small>{r.country || ''}</small>
                    </span>
                    <small>{r.latitude.toFixed(4)}, {r.longitude.toFixed(4)}</small>
                  </div>
                )
              })
              : <div className="result">No matches found</div>}
          </div>
        )}

        <div className="row modal-row">
          <div className="field">
            <label htmlFor="lat">Latitude</label>
            <input id="lat" className="input" type="number" step="any" value={lat} placeholder="12.9716" onChange={(e) => setLat(e.target.value)} inputMode="decimal" />
          </div>
          <div className="field">
            <label htmlFor="lon">Longitude</label>
            <input id="lon" className="input" type="number" step="any" value={lon} placeholder="77.5946" onChange={(e) => setLon(e.target.value)} inputMode="decimal" />
          </div>
        </div>
        <div className="field">
          <label htmlFor="label">Label for this location</label>
          <input id="label" className="input" value={label} placeholder="Home" onChange={(e) => setLabel(e.target.value)} />
        </div>
        <div className="hint">{hint}</div>
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="button" className="btn primary" onClick={save} disabled={!online}>Save location</button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
