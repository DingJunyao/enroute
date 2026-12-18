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

export type TrafficLevel = 'smooth' | 'slow' | 'congested' | 'severe' | 'unknown'

export interface TrafficSegment {
  level: TrafficLevel
  path: [number, number][]
}

export interface AvoidOptions {
  tolls: boolean
  ferry: boolean
  highway: boolean
}

export interface AvoidSatisfied {
  tolls: boolean
  ferry: boolean
  highway: boolean
}

export interface AvoidTradeoff {
  distance_m: number
  duration_s: number
  duration_max_s?: number
  cost_yuan: number
}

export interface AvoidCandidate {
  strategy: number | string | null
  label: string
  distance_m: number
  duration_s: number
  duration_max_s?: number
  toll_yuan: number | null
  toll_distance_m?: number | null
  has_toll?: boolean
  has_ferry: boolean
  ferry_steps?: Array<Record<string, any>>
  realtime?: boolean
  supported?: boolean
  satisfied: AvoidSatisfied
  cost_yuan?: number
}

export interface AvoidResult {
  requested: AvoidSatisfied
  satisfied: AvoidSatisfied
  all_satisfied: boolean
  supported?: boolean
  strategy?: number | string | null
  strategy_label?: string
  primary_strategy?: number | string | null
  primary_label?: string
  selected_is_primary?: boolean
  candidates: AvoidCandidate[]
  candidate_count?: number
  primary?: AvoidCandidate
  tradeoff?: AvoidTradeoff
}

/** 路线耗时区间 / 轮渡 / 避让元数据（各页面共用） */
export interface RouteTiming {
  duration_s?: number
  duration_drive_s?: number
  duration_max_s?: number
  ferry_count?: number
  ferry_names?: string[]
  ferry_wait_s?: number
  ferry_wait_max_s?: number
  has_toll?: boolean
  avoid?: AvoidResult | Record<string, never>
  avoid_tradeoff?: AvoidTradeoff | null
}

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
  /** 每个环内侧是高值区还是低值区（后端按平滑场采样标注；旧结果可能缺省） */
  sides?: Array<'high' | 'low'>
}

export interface FocusResult {
  name: string
  lng: number
  lat: number
  ok: boolean
  duration_s: number | null
  distance_m: number | null
  cost_yuan: number | null
  error?: string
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
  /** 重点地点的实测取值（各 1 次请求），并对周边网格做局部校正 */
  focus_results?: FocusResult[]
  focus_radius_km?: number
  grid_meta: { angles_deg: number[]; radii_km: number[] }
  /** 极坐标网格（半径行 × 角度列），用于本地插值悬停读数 */
  grids: {
    time_grid: number[][]
    distance_grid: number[][]
    cost_grid: number[][]
  }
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

export interface CompareLeg extends RouteTiming {
  label: string
  distance_m: number
  duration_s: number
  path: [number, number][]
  toll_yuan: number | null
  toll_distance_m?: number | null
  fuel_yuan: number
  toll_cost_yuan: number
  cost_yuan: number
  policy: Policy
  has_ferry?: boolean
  avoided_ferry?: boolean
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
  /** 载客段实际使用的策略（auto 时已按高速费承担方式解析） */
  policy?: Policy
  policy_choice?: 'auto' | Policy
  policy_source?: 'auto' | 'manual'
  eta_pickup?: string
  eta_pickup_max?: string
  deadline_dt?: string | null
  /** 预计到达上车点 - 截止时间（秒），负数表示提前 */
  arrival_delta_s?: number | null
  arrival_delta_max_s?: number | null
  feasible: boolean
  /** 期望到达可行，但最坏等待会超过截止 */
  deadline_risk?: boolean
  latest_depart?: string | null
  latest_depart_safe?: string | null
  total_distance_m: number
  total_duration_s: number
  total_duration_max_s?: number
  extra_duration_max_s?: number
  total_fuel_yuan?: number
  total_toll_yuan?: number
  total_cost_yuan?: number
  extra_distance_m: number
  extra_duration_s: number
  fuel_delta_yuan: number
  toll_delta_yuan?: number
  toll_extra_yuan: number
  toll_borne_yuan: number
  toll_saving_yuan?: number
  toll_passenger_yuan?: number
  net_yuan: number
  net_per_hour_yuan: number | null
}

export interface CompareResult {
  baseline: {
    distance_m: number
    duration_s: number
    toll_yuan: number | null
    fuel_yuan: number
    toll_cost_yuan: number
    cost_yuan: number
    path: [number, number][]
    policy: Policy
    has_ferry?: boolean
    avoided_ferry?: boolean
  } & RouteTiming
  results: CompareRow[]
  depart_at: string
  provider: string
  priority: string
  best_id: number | null
  policies: { baseline: Policy; pickup: Policy; final: Policy }
  order_policy_defaults: Record<string, Policy>
}

export interface InsertResult {
  baseline: {
    distance_m: number
    duration_s: number
    toll_yuan: number | null
    cost_yuan: number
    path: [number, number][]
    traffic: TrafficSegment[]
    traffic_source: 'realtime' | 'estimated'
    has_ferry: boolean
    avoided_ferry: boolean
  } & RouteTiming
  inserted: {
    distance_m: number
    duration_s: number
    toll_yuan: number | null
    cost_yuan: number
    path: [number, number][]
    traffic: TrafficSegment[]
    traffic_source: 'realtime' | 'estimated' | 'mixed'
    has_ferry: boolean
    avoided_ferry: boolean
  } & RouteTiming
  deltas: {
    distance_m: number
    duration_s: number
    duration_max_s?: number
    fuel_yuan: number
    toll_yuan: number
    cost_yuan: number
  }
  segments: Array<{
    from_index: number
    to_index: number
    distance_m: number
    duration_s: number
    toll_yuan: number | null
    fuel_yuan: number
    toll_cost_yuan: number
    cost_yuan: number
    path: [number, number][]
    policy: Policy
    traffic: TrafficSegment[]
    traffic_source: 'realtime' | 'estimated'
    has_ferry: boolean
    avoided_ferry: boolean
  } & RouteTiming>
  waypoints: Array<{ name: string; lng: number; lat: number }>
  policy: Policy
  segment_policies: Policy[]
  depart_at: string
  provider: string
}

/** 插入点代价等值线：单个候选插入点的计算结果 */
export interface InsertContourSample {
  i: number
  j: number
  lng: number
  lat: number
  ok: boolean
  error?: string | null
  inserted_distance_m: number | null
  inserted_duration_s: number | null
  inserted_cost_yuan: number | null
  delta_distance_m: number | null
  delta_duration_s: number | null
  delta_cost_yuan: number | null
}

export type ContourMetricKey = 'distance' | 'time' | 'cost'

/** 插入点代价等值线完整结果 */
export interface InsertContourResult {
  origin: { name?: string; lng: number; lat: number }
  dest: { name?: string; lng: number; lat: number }
  baseline: {
    distance_m: number
    duration_s: number
    cost_yuan: number
    toll_yuan?: number | null
    path: [number, number][]
  }
  params: {
    policy: Policy
    resolution: 'coarse' | 'medium' | 'fine'
    grid_rows: number
    grid_cols: number
    sample_count: number
    half_w_m?: number
    corridor_ratio: number
    margin_ratio: number
    depart_at: string | null
    realtime: boolean
    levels: Record<ContourMetricKey, number[]>
    color_range: Record<ContourMetricKey, [number, number]>
  }
  grid: {
    /** positions[j][i] = [lng, lat]；j=横向行，i=沿轴列 */
    positions: [number, number][][]
    /** 相对直达的增量（米 / 秒 / 元） */
    delta: Record<ContourMetricKey, number[][]>
    /** 插入后的绝对值 */
    inserted: Record<ContourMetricKey, number[][]>
  }
  contours: {
    distance_contours: ContourItem[]
    time_contours: ContourItem[]
    cost_contours: ContourItem[]
  }
  samples: InsertContourSample[]
  ok_rate: number
  provider: string
}

export interface InsertContourSummary {
  id: number
  label: string
  origin_name: string
  origin_lng: number
  origin_lat: number
  dest_name: string
  dest_lng: number
  dest_lat: number
  provider: string
  params: Record<string, any>
  ok_rate: number | null
  duration_ms: number | null
  computed_at: string | null
}

export interface InsertContourFull extends InsertContourSummary {
  result: InsertContourResult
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

// ---- 登录与多用户 ----

export interface AuthUser {
  id: number
  username: string
  is_admin: boolean
  created_at: string | null
}

export interface AuthPayload {
  token: string
  user: AuthUser
}

export type RegMode = 'open' | 'invite' | 'closed'

export interface RegisterInfo {
  has_users: boolean
  mode: RegMode
}

export interface InviteCodeItem {
  id: number
  code: string
  created_at: string | null
  used_by: number | null
  used_at: string | null
}


/** order_watch 采集的订单（实验：地理编码 + 地图可视化） */
export interface CollectedOrder {
  id: number
  platform: string
  sources: string[]
  source?: string
  depart_start: string
  depart_end?: string
  origin: string
  dest: string
  origin_district?: string
  dest_district?: string
  price_yuan?: number
  price2_yuan?: number
  bonus_yuan?: number
  seat?: string
  match_pct?: number
  order_mileage_km?: number
  pickup?: { lng: number; lat: number; poi_name?: string; district?: string }
  dropoff?: { lng: number; lat: number; poi_name?: string; district?: string }
  route?: [number, number][] | null
  blocked?: boolean
  first_seen?: string
  last_seen?: string
  seen_count?: number
}

export interface CollectedData {
  generated_at: string | null
  total_in_db: number
  geo_ok: number
  routed: number
  /** 交通枢纽（火车站/客运站/汽车站/机场），供「屏蔽枢纽附近订单」用 */
  hubs?: { name: string; city: string; lng: number; lat: number }[]
  orders: CollectedOrder[]
}
