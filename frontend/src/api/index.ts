import { client } from './client'
import type {
  AnalysisFull,
  AnalysisSummary,
  AppConfig,
  AuthPayload,
  AuthUser,
  AvoidOptions,
  CompareResult,
  InsertContourFull,
  InsertContourSummary,
  InsertResult,
  InviteCodeItem,
  JobView,
  Place,
  Policy,
  PoiItem,
  QueryPointResult,
  RegMode,
  RegisterInfo,
  RideOrder,
  RouteResult,
  CollectedData,
} from '../types'

// ---- auth ----
export const fetchRegisterInfo = () => client.get<RegisterInfo>('/auth/register-info').then((r) => r.data)
export const loginApi = (username: string, password: string) =>
  client.post<AuthPayload>('/auth/login', { username, password }).then((r) => r.data)
export const registerApi = (username: string, password: string, invite_code?: string) =>
  client.post<AuthPayload>('/auth/register', { username, password, invite_code }).then((r) => r.data)
export const logoutApi = () => client.post('/auth/logout').then((r) => r.data)
export const fetchMe = () => client.get<AuthUser>('/auth/me').then((r) => r.data)
export const changePasswordApi = (old_password: string, new_password: string) =>
  client.post('/auth/change-password', { old_password, new_password }).then((r) => r.data)
export const fetchAuthSettings = () => client.get<{ mode: RegMode }>('/auth/settings').then((r) => r.data)
export const saveAuthSettings = (mode: RegMode) =>
  client.put<{ mode: RegMode }>('/auth/settings', { mode }).then((r) => r.data)
export const listInviteCodes = () => client.get<InviteCodeItem[]>('/auth/invite-codes').then((r) => r.data)
export const createInviteCodes = (count: number) =>
  client.post<InviteCodeItem[]>('/auth/invite-codes', { count }).then((r) => r.data)
export const revokeInviteCode = (id: number) => client.delete(`/auth/invite-codes/${id}`).then((r) => r.data)

// ---- config / settings ----
export const fetchConfig = () => client.get<AppConfig>('/config').then((r) => r.data)
export const saveConfig = (patch: { providers?: any; defaults?: any }) =>
  client.put<AppConfig>('/config', patch).then((r) => r.data)
export const saveSettings = (settings: Record<string, any>) =>
  client.put<any>('/settings', { settings }).then((r) => r.data)
export const testProvider = (provider: string) =>
  client.post<{ ok: boolean; message: string; sample?: any; elapsed_ms?: number }>('/providers/test', { provider }).then((r) => r.data)

// ---- places ----
export const listPlaces = () => client.get<Place[]>('/places').then((r) => r.data)
export const createPlace = (data: Partial<Place>) => client.post<{ id: number }>('/places', data).then((r) => r.data)
export const updatePlace = (id: number, data: Partial<Place>) => client.put(`/places/${id}`, data).then((r) => r.data)
export const deletePlace = (id: number) => client.delete(`/places/${id}`).then((r) => r.data)
export const searchPlaces = (params: { q: string; city?: string; lng?: number; lat?: number; provider?: string }) =>
  client.get<{ provider: string; results: PoiItem[] }>('/places/search', { params }).then((r) => r.data)

// ---- orders ----
export const listOrders = () => client.get<RideOrder[]>('/orders').then((r) => r.data)
export const fetchCollectedOrders = () => client.get<CollectedData>('/collected_orders').then((r) => r.data)
export const runCollectedTask = (action: string, params: Record<string, unknown> = {}) =>
  client.post<{ ok: boolean; action: string; pid: number }>('/collected/run', { action, params }).then((r) => r.data)
export const collectedTaskStatus = () =>
  client.get<{ running: boolean; action: string | null; started: string | null; lines: string[]; exit: number | null }>(
    '/collected/status',
  ).then((r) => r.data)
export const stopCollectedTask = () => client.post<{ ok: boolean }>('/collected/stop').then((r) => r.data)
/** 报告需要登录令牌：用 axios 下载成 blob（直接开新标签的裸导航不带 Authorization，会 401） */
export const fetchCollectedReportBlob = () =>
  client.get('/collected/report', { responseType: 'blob' }).then((r) => r.data as Blob)
/** 核对页同上（图片已内嵌 base64，blob iframe 里相对路径不可用） */
export const fetchCollectedAuditBlob = () =>
  client.get('/collected/audit', { responseType: 'blob' }).then((r) => r.data as Blob)
export const collectedOrdersApiUrl = '/api/collected_orders'
export const blockCollectedOrder = (id: number, blocked: boolean) =>
  client.post<{ ok: boolean }>('/collected/block', { id, blocked }).then((r) => r.data)
export const overrideCollectedOrder = (body: { id: number; side: string; lng: number; lat: number; name: string }) =>
  client.post<{ ok: boolean }>('/collected/override', body).then((r) => r.data)
export const createOrder = (data: Partial<RideOrder>) => client.post<{ id: number }>('/orders', data).then((r) => r.data)
export const updateOrder = (id: number, data: Partial<RideOrder>) => client.put(`/orders/${id}`, data).then((r) => r.data)
export const deleteOrder = (id: number) => client.delete(`/orders/${id}`).then((r) => r.data)

// ---- route ----
export const queryRoute = (body: {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  waypoints?: Array<{ lng: number; lat: number }>
  policy?: Policy
  depart_at?: string | null
  avoid?: AvoidOptions
  provider?: string
  force?: boolean
}) => client.post<RouteResult>('/route', body).then((r) => r.data)

// ---- analysis ----
export const startAnalysis = (body: any) =>
  client.post<{ cached: boolean; job_id: string | null; analysis_id: number | null }>('/analysis/jobs', body).then((r) => r.data)
export const listAnalyses = () => client.get<AnalysisSummary[]>('/analyses').then((r) => r.data)
export const getAnalysis = (id: number) => client.get<AnalysisFull>(`/analyses/${id}`).then((r) => r.data)
export const deleteAnalysis = (id: number) => client.delete(`/analyses/${id}`).then((r) => r.data)
export const recomputeAnalysis = (id: number) =>
  client.post<{ job_id: string }>(`/analyses/${id}/recompute`).then((r) => r.data)
export const recontourAnalysis = (id: number, levels: { time?: number[]; distance?: number[]; cost?: number[] }) =>
  client
    .post<AnalysisFull>(`/analyses/${id}/recontour`, {
      time_levels: levels.time,
      distance_levels: levels.distance,
      cost_levels: levels.cost,
    })
    .then((r) => r.data)
export const queryAnalysisPoint = (id: number, lng: number, lat: number) =>
  client.get<QueryPointResult>(`/analyses/${id}/query`, { params: { lng, lat } }).then((r) => r.data)

// ---- compare / insert ----
export const startCompare = (body: {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  depart_at?: string | null
  order_ids: number[]
  priority: 'net' | 'extra_time' | 'extra_distance'
  baseline_policy?: Policy
  pickup_leg_policy?: Policy
  final_leg_policy?: Policy
  order_policies?: Record<string, 'auto' | Policy>
  avoid?: AvoidOptions
  provider?: string
}) => client.post<{ job_id: string }>('/compare/jobs', body).then((r) => r.data)

export const startInsert = (body: {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  depart_at?: string | null
  waypoints: Array<{ name?: string; lng: number; lat: number }>
  policy?: Policy
  segment_policies?: Policy[]
  avoid?: AvoidOptions
  provider?: string
}) => client.post<{ job_id: string }>('/insert/jobs', body).then((r) => r.data)

export const startInsertContour = (body: {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  depart_at?: string | null
  policy?: Policy
  resolution?: 'coarse' | 'medium' | 'fine'
  corridor_ratio?: number | null
  margin_ratio?: number | null
  avoid?: AvoidOptions
  provider?: string
  force?: boolean
}) =>
  client
    .post<{ cached: boolean; job_id: string | null; contour_id: number | null }>('/insert/contour/jobs', body)
    .then((r) => r.data)
export const listInsertContours = () => client.get<InsertContourSummary[]>('/insert-contours').then((r) => r.data)
export const getInsertContour = (id: number) =>
  client.get<InsertContourFull>(`/insert-contours/${id}`).then((r) => r.data)
export const deleteInsertContour = (id: number) => client.delete(`/insert-contours/${id}`).then((r) => r.data)
export const recomputeInsertContour = (id: number) =>
  client.post<{ job_id: string }>(`/insert-contours/${id}/recompute`).then((r) => r.data)
export const recontourInsertContour = (id: number, levels: { time?: number[]; distance?: number[]; cost?: number[] }) =>
  client
    .post<InsertContourFull>(`/insert-contours/${id}/recontour`, {
      time_levels: levels.time,
      distance_levels: levels.distance,
      cost_levels: levels.cost,
    })
    .then((r) => r.data)

// ---- jobs ----
export const getJob = <T>(jobId: string) => client.get<JobView<T>>(`/jobs/${jobId}`).then((r) => r.data)

// 轮询任务直至完成
export function pollJob<T>(jobId: string, onProgress?: (p: number) => void, interval = 700): Promise<T> {
  return new Promise((resolve, reject) => {
    const timer = setInterval(async () => {
      try {
        const job = await getJob<T>(jobId)
        onProgress?.(job.progress)
        if (job.status === 'done') {
          clearInterval(timer)
          resolve(job.result as T)
        } else if (job.status === 'error') {
          clearInterval(timer)
          reject(new Error(job.error || '任务失败'))
        }
      } catch (e) {
        clearInterval(timer)
        reject(e as Error)
      }
    }, interval)
  })
}

// ---- data ----
export const exportData = (includeKeys: boolean) =>
  client.get('/data/export', { params: { include_keys: includeKeys } }).then((r) => r.data)
export const importData = (data: any, mode: 'merge' | 'replace') =>
  client.post('/data/import', { data, mode }).then((r) => r.data)
