/** 与后端 API 对应的共享类型。坐标统一 GCJ02。 */

export interface LngLat {
  lng: number
  lat: number
}

export interface Place {
  id: number
  name: string
  address: string
  notes: string
  lng: number | null
  lat: number | null
}

export interface RideOrder {
  id: number
  name: string
  pickup_name: string
  pickup_lng: number | null
  pickup_lat: number | null
  dropoff_name: string
  dropoff_lng: number | null
  dropoff_lat: number | null
  mode: 'exclusive' | 'shared'
  revenue: number
  toll_option: 'driver_all' | 'share_50' | 'passenger_pays'
  deadline: string | null
  notes: string
}

export type Policy = 'time' | 'distance' | 'cost'

export interface RouteResult {
  distance_m: number
  duration_s: number
  toll_yuan: number | null
  toll_distance_m: number | null
  path: [number, number][]
  provider: string
  realtime: boolean
  policy?: string
}

export interface Sample {
  direction: number
  bearing: number
  radius_km: number
  lng: number
  lat: number
  ok: boolean
  error?: string
  distance_m: number | null
  duration_s: number | null
  cost_yuan: number | null
  toll_yuan?: number | null
}

export interface ContourItem {
  level: number
  rings: [number, number][][]
}

export interface IsochroneResult {
  origin: { lng: number; lat: number }
  params: {
    policy: Policy
    radii_km: number[]
    realtime: boolean
    depart_at: string | null
    levels: { time: number[]; distance: number[]; cost: number[] }
  }
  samples: Sample[]
  grid_meta: { angles_deg: number[]; radii_km: number[] }
  contours: {
    time_contours: ContourItem[]
    distance_contours: ContourItem[]
    cost_contours: ContourItem[]
  }
  ok_rate: number
  provider: string
  realtime: boolean
}

export interface AnalysisSummary {
  id: number
  label: string
  origin_name: string
  origin_lng: number
  origin_lat: number
  provider: string
  params: Record<string, any>
  ok_rate: number | null
  duration_ms: number | null
  computed_at: string | null
}

export interface AnalysisFull extends AnalysisSummary {
  result: IsochroneResult
}

export interface CompareLeg {
  label: string
  distance_m: number
  duration_s: number
  path: [number, number][]
  toll_yuan: number | null
}

export interface CompareRow {
  id: number
  name: string
  mode: 'exclusive' | 'shared'
  revenue: number
  toll_option: string
  deadline: string | null
  pickup: { name: string; lng: number; lat: number }
  dropoff: { name: string; lng: number; lat: number }
  error?: string
  legs?: CompareLeg[]
  eta_pickup?: string
  deadline_dt?: string | null
  feasible: boolean
  latest_depart?: string | null
  total_distance_m: number
  total_duration_s: number
  extra_distance_m: number
  extra_duration_s: number
  fuel_delta_yuan: number
  toll_extra_yuan: number
  toll_borne_yuan: number
  net_yuan: number
  net_per_hour_yuan: number | null
}

export interface CompareResult {
  baseline: { distance_m: number; duration_s: number; toll_yuan: number | null; path: [number, number][] }
  results: CompareRow[]
  depart_at: string
  provider: string
  priority: string
  best_id: number | null
}

export interface InsertResult {
  baseline: { distance_m: number; duration_s: number; toll_yuan: number | null; cost_yuan: number; path: [number, number][] }
  inserted: { distance_m: number; duration_s: number; toll_yuan: number | null; cost_yuan: number; path: [number, number][] }
  deltas: { distance_m: number; duration_s: number; fuel_yuan: number; toll_yuan: number; cost_yuan: number }
  segments: Array<{ from_index: number; to_index: number; distance_m: number; duration_s: number; toll_yuan: number | null; path: [number, number][] }>
  waypoints: Array<{ name: string; lng: number; lat: number }>
  depart_at: string
  provider: string
}

export interface JobView<T = any> {
  id: string
  type: string
  status: 'running' | 'done' | 'error'
  progress: number
  result: T | null
  error: string | null
}

export interface ProviderMeta {
  id: string
  label: string
  description: string
  capabilities: {
    realtime_traffic: boolean
    toll_amount: boolean
    toll_distance: boolean
    geocode: boolean
    poi_search: boolean
  }
  ready: boolean
  concurrency: number
  required_fields: string[]
  jsapi_fields: string[]
}

export interface ProviderView {
  ws_ready: boolean
  jsapi_ready: boolean
  meta: ProviderMeta
  [field: string]: any
}

export interface AppConfig {
  providers: Record<string, ProviderView>
  defaults: {
    routing_provider: string
    display_engine: 'leaflet' | 'amap'
    tile_source: string
    tianditu_tk: string
    city: string
  }
  settings: Record<string, any>
  effective: { routing_provider: string | null; is_demo: boolean; error?: string }
  time_model: {
    weekday: number[]
    weekend: number[]
    default_weekday: number[]
    default_weekend: number[]
  }
}

export interface PoiItem {
  name: string
  address: string
  lng: number
  lat: number
}

export interface QueryPointResult {
  lng: number
  lat: number
  bearing_deg: number
  distance_to_origin_m: number
  duration_s: number
  distance_m: number
  cost_yuan: number
  note: string
}
