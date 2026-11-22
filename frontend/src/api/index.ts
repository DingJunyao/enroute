import { client } from './client'
import type {
  AnalysisFull,
  AnalysisSummary,
  AppConfig,
  CompareResult,
  InsertResult,
  JobView,
  Place,
  Policy,
  PoiItem,
  QueryPointResult,
  RideOrder,
  RouteResult,
} from '../types'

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
  client.post<AnalysisFull>(`/analyses/${id}/recontour`, levels).then((r) => r.data)
export const queryAnalysisPoint = (id: number, lng: number, lat: number) =>
  client.get<QueryPointResult>(`/analyses/${id}/query`, { params: { lng, lat } }).then((r) => r.data)

// ---- compare / insert ----
export const startCompare = (body: {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  depart_at?: string | null
  order_ids: number[]
  priority: 'net' | 'extra_time' | 'extra_distance'
  provider?: string
}) => client.post<{ job_id: string }>('/compare/jobs', body).then((r) => r.data)

export const startInsert = (body: {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  depart_at?: string | null
  waypoints: Array<{ name?: string; lng: number; lat: number }>
  provider?: string
}) => client.post<{ job_id: string }>('/insert/jobs', body).then((r) => r.data)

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
