import { API_BASE_URL } from '../config'
import type { HistoryRow, Snapshot } from '../types'
import type { Session } from './storage'

export class ApiError extends Error {
  status: number
  code?: string

  constructor(message: string, status: number, code?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

type RequestOptions = {
  method?: 'GET' | 'POST' | 'DELETE'
  body?: unknown
  /** Skip auth header (used by login). */
  anonymous?: boolean
}

async function request<T>(
  path: string,
  session: Session | null,
  options: RequestOptions = {},
): Promise<T> {
  const base = (session?.serverUrl || API_BASE_URL).replace(/\/+$/, '')
  const method = options.method || 'GET'
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (session?.token && !options.anonymous) {
    headers.Authorization = `Bearer ${session.token}`
  }
  // The backend enforces an explicit same-origin Origin on writes. Native fetch
  // omits Origin, so send the configured public origin of this deployment.
  if (method !== 'GET') {
    headers.Origin = base
  }
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
  }

  const response = await fetch(`${base}${path}`, {
    method,
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  })
  const text = await response.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = null
  }
  if (!response.ok) {
    throw new ApiError(
      data?.message || `${path} → HTTP ${response.status}`,
      response.status,
      data?.error,
    )
  }
  return data as T
}

export async function mobileLogin(
  serverUrl: string,
  username: string,
  password: string,
): Promise<{ token: string; expires_at: number; user: string | null }> {
  return request('/api/mobile/login', { token: '', serverUrl }, {
    method: 'POST',
    anonymous: true,
    body: { username, password },
  })
}

export async function mobileLogout(session: Session): Promise<void> {
  await request('/api/mobile/logout', session, { method: 'POST' })
}

export async function getSnapshot(session: Session): Promise<Snapshot> {
  return request<Snapshot>('/api/mobile/snapshot', session)
}

export async function getHistory(session: Session, hours = 6): Promise<HistoryRow[]> {
  const data = await request<{ readings: HistoryRow[] }>(
    `/api/history?hours=${hours}`,
    session,
  )
  return data.readings || []
}

export async function setFanSpeed(session: Session, speed: number): Promise<Record<string, unknown>> {
  return request('/api/control/fan', session, { method: 'POST', body: { speed } })
}

export async function setControlMode(
  session: Session,
  mode: 'auto' | 'manual',
): Promise<Record<string, unknown>> {
  return request('/api/control/mode', session, { method: 'POST', body: { mode } })
}

export type PushRegistration = {
  token: string
  platform: 'android' | 'ios'
  device_name?: string
  live_notification: boolean
  widget_enabled: boolean
}

export async function registerPushToken(
  session: Session,
  payload: PushRegistration,
): Promise<void> {
  await request('/api/mobile/push-token', session, { method: 'POST', body: payload })
}

export async function unregisterPushToken(session: Session, token: string): Promise<void> {
  await request('/api/mobile/push-token', session, { method: 'DELETE', body: { token } })
}

export async function getPushStatus(
  session: Session,
): Promise<{ thresholds: number[]; cooldown_seconds: number }> {
  return request('/api/mobile/push/status', session)
}

export async function setPushThresholds(
  session: Session,
  thresholds: number[],
): Promise<void> {
  await request('/api/mobile/push/thresholds', session, {
    method: 'POST',
    body: { thresholds },
  })
}
