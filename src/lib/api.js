async function getJson(url) {
  const response = await fetch(url)
  if (!response.ok) throw new Error(`${url} → ${response.status}`)
  return response.json()
}

export const getLatest = () => getJson('/api/latest')
export const getHistory = (hours) => getJson(`/api/history?hours=${hours}`)
export const getHistoryFull = () => getJson('/api/history?hours=168&limit=10000')
export const getOutdoor = (hours = 168) => getJson(`/api/outdoor?hours=${hours}`)
export const getInsights = () => getJson('/api/insights')
export const getGeocode = (q) => getJson(`/api/geocode?q=${encodeURIComponent(q)}`)

export async function saveLocation(name, latitude, longitude) {
  const response = await fetch('/api/location', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, latitude, longitude }),
  })
  if (!response.ok) throw new Error(`save failed (${response.status})`)
  return response.json()
}
