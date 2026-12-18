<script setup lang="ts">
/**
 * 插入点代价等值线：以直达最优路线为轴、向两侧展开走廊采样候选插入点，
 * 对每个点计算 O→P→D 的插入行程，与直达 O→D 对比，
 * 用分层设色等高线展示「插入点放在不同位置，路程/时间/成本如何变化」。
 */
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Position, Delete, RefreshRight } from '@element-plus/icons-vue'
import MapContainer from '../components/MapContainer.vue'
import PlacePicker, { type PickedPoint } from '../components/PlacePicker.vue'
import RouteAvoidOptions from '../components/RouteAvoidOptions.vue'
import { usePlacesStore } from '../stores/places'
import {
  deleteInsertContour,
  getInsertContour,
  listInsertContours,
  pollJob,
  recomputeInsertContour,
  recontourInsertContour,
  startInsertContour,
} from '../api'
import type {
  AvoidOptions,
  ContourItem,
  ContourMetricKey,
  InsertContourResult,
  InsertContourSummary,
  Policy,
} from '../types'
import { fmtDistance, fmtDuration, fmtMoney, fmtSigned, POLICY_LABELS } from '../utils/format'
import { DEFAULT_AVOID } from '../utils/routeInfo'
import type { OverlaySpec } from '../map'

const router = useRouter()
const places = usePlacesStore()
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const origin = ref<PickedPoint | null>(null)
const dest = ref<PickedPoint | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const policy = ref<Policy>('time')
const resolution = ref<'coarse' | 'medium' | 'fine'>('medium')
/** 走廊半宽 / 直线距离（百分比） */
const corridorPct = ref(35)
const avoid = ref<AvoidOptions>({ ...DEFAULT_AVOID })

const running = ref(false)
const progress = ref(0)
const result = ref<InsertContourResult | null>(null)
/** 点选的插入点：坐标即点击位置；数值为已存网格的插值估算（与色带同源） */
interface PickedInsertion {
  lng: number
  lat: number
  delta: Record<ContourMetricKey, number>
}
const picked = ref<PickedInsertion | null>(null)
const history = ref<InsertContourSummary[]>([])
const currentId = ref<number | null>(null)
const cachedHit = ref(false)
/** 载入历史时同步表单，避免触发 clearResult 把刚载入的结果清掉 */
let syncing = false
const hoverTip = ref<{
  x: number
  y: number
  flip: boolean
  items: Array<{ text: string; color: string }>
} | null>(null)

const RES = {
  coarse: { count: 40, label: '粗' },
  medium: { count: 84, label: '中' },
  fine: { count: 144, label: '细' },
} as const
const resInfo = computed(() => RES[resolution.value])
const estCalls = computed(() => resInfo.value.count * 2)

// 颜色语义统一：靠路线（代数低）为绿，靠边缘（代价高）为红，三个指标一致
const RAMP_GREEN_RED = ['#67c23a', '#8fd048', '#c9d95a', '#e6a23c', '#f0855a', '#f56c6c']

const METRIC_META = {
  distance: {
    label: '额外路程',
    unit: 'km',
    palette: RAMP_GREEN_RED,
  },
  time: {
    label: '额外耗时',
    unit: '分钟',
    palette: RAMP_GREEN_RED,
  },
  cost: {
    label: '额外成本',
    unit: '元',
    palette: RAMP_GREEN_RED,
  },
} as const
const METRIC_KEYS: ContourMetricKey[] = ['distance', 'time', 'cost']

const DISPLAY_KEY = 'enroute.insertContour.metric'
const savedMetric = localStorage.getItem(DISPLAY_KEY)
const displayMetric = ref<ContourMetricKey>(
  savedMetric === 'time' || savedMetric === 'distance' || savedMetric === 'cost' ? savedMetric : 'time',
)

/** 等值线阈值：每个指标只填最大档 + 分度（显示单位：分 / km / 元），档位自动展开 */
const LEVEL_CFG_KEY = 'enroute.insertContour.levelCfg'
const levelCfg = reactive<Record<ContourMetricKey, { max: number; step: number }>>(
  JSON.parse(localStorage.getItem(LEVEL_CFG_KEY) || 'null') || {
    time: { max: 10, step: 2 },
    distance: { max: 10, step: 2 },
    cost: { max: 20, step: 5 },
  },
)
/** 最大档上限（按显示单位） */
const LEVEL_MAX_LIMIT: Record<ContourMetricKey, number> = { time: 120, distance: 100, cost: 200 }
/** 显示单位 → 后端原始单位（秒 / 米 / 元） */
const METRIC_UNIT_SCALE: Record<ContourMetricKey, number> = { time: 60, distance: 1000, cost: 1 }

watch(levelCfg, (cfg) => localStorage.setItem(LEVEL_CFG_KEY, JSON.stringify(cfg)), { deep: true })

/** 由「最大 + 分度」展开档位：分度, 2×分度, …, 最大值（显示单位） */
function buildSteps(max: number, step: number): number[] {
  const m = Math.max(1, Math.round(max))
  const s = Math.max(1, Math.round(step))
  if (s >= m) return [m]
  const out: number[] = []
  for (let v = s; v < m; v += s) out.push(v)
  out.push(m)
  return out
}

function levelSteps(metric: ContourMetricKey): number[] {
  return buildSteps(levelCfg[metric].max, levelCfg[metric].step)
}

/** 档位换算成后端单位（时间秒 / 距离米 / 成本元） */
function levelValues(metric: ContourMetricKey): number[] {
  return levelSteps(metric).map((v) => v * METRIC_UNIT_SCALE[metric])
}

/** 地图上实际渲染的档位（来自结果参数，而非表单草稿） */
function displayedLevels(metric: ContourMetricKey): number[] {
  const raw = result.value?.params.levels?.[metric] || []
  return [...new Set(raw.filter((v) => v > 0))].sort((a, b) => a - b)
}

/** 历史分析参数回填：从原始档位列表反推「最大 + 分度」（显示单位）。
 *  末档可能被最大值截短（如 …,25,30,32），分度取间隔中位数而不是最小值 */
function syncLevelForm(metric: ContourMetricKey, levels: number[]) {
  const arr = [...new Set(levels.filter((v) => v > 0))].sort((a, b) => a - b)
  if (!arr.length) return
  const scale = METRIC_UNIT_SCALE[metric]
  const disp = arr.map((v) => Math.round(v / scale))
  levelCfg[metric].max = Math.max(1, disp[disp.length - 1])
  const gaps = disp.slice(1).map((v, i) => v - disp[i]).filter((g) => g > 0).sort((a, b) => a - b)
  const median = gaps.length ? gaps[Math.floor(gaps.length / 2)] : disp[0]
  levelCfg[metric].step = Math.max(1, Math.round(median))
}

// 最大值调小后，分度不能超过它
METRIC_KEYS.forEach((m) => {
  watch(
    () => levelCfg[m].max,
    (mx) => {
      if (levelCfg[m].step > mx) levelCfg[m].step = Math.max(1, Math.round(mx))
    },
  )
})

function fmtDelta(metric: ContourMetricKey, v: number): string {
  if (metric === 'distance') return `${fmtSigned(v / 1000, 1)} km`
  if (metric === 'time') return `${fmtSigned(v / 60, 0)} 分`
  return `${fmtSigned(v, 1)} 元`
}
function fmtLevel(metric: ContourMetricKey, v: number): string {
  if (metric === 'distance') return `${(v / 1000).toFixed(v % 1000 ? 1 : 0)} km`
  if (metric === 'time') return `${Math.round(v / 60)} 分`
  return `¥${v.toFixed(1)}`
}

const canRun = computed(() => origin.value?.lng != null && dest.value?.lng != null)

onMounted(async () => {
  await Promise.all([places.fetch(), refreshHistory()])
  const home = places.items.find((p) => p.name.includes('家') && p.lng != null)
  const company = places.items.find((p) => p.name.includes('公司') && p.lng != null)
  if (home) origin.value = { name: home.name, lng: home.lng!, lat: home.lat! }
  if (company) dest.value = { name: company.name, lng: company.lng!, lat: company.lat! }
  if (origin.value?.lng != null && dest.value?.lng != null) {
    setTimeout(() => mapRef.value?.fitPoints([
      { lng: origin.value!.lng!, lat: origin.value!.lat! },
      { lng: dest.value!.lng!, lat: dest.value!.lat! },
    ]), 300)
  }
  mapRef.value?.onClick((pos) => onMapClick(pos.lng, pos.lat))
  mapRef.value?.onMouseMove(onHover)
  mapRef.value?.onMouseOut(() => (hoverTip.value = null))
})

// 起终点实时上图
const pointMarkers = computed<OverlaySpec[]>(() => {
  const specs: OverlaySpec[] = []
  if (origin.value?.lng != null) {
    specs.push({ kind: 'marker', group: 'points', id: 'o', pos: { lng: origin.value.lng, lat: origin.value.lat! }, opts: { label: origin.value.name || '起点', color: '#f56c6c' } })
  }
  if (dest.value?.lng != null) {
    specs.push({ kind: 'marker', group: 'points', id: 'd', pos: { lng: dest.value.lng, lat: dest.value.lat! }, opts: { label: dest.value.name || '终点', color: '#f56c6c' } })
  }
  if (picked.value) {
    specs.push({ kind: 'marker', group: 'points', id: 'pick', pos: { lng: picked.value.lng, lat: picked.value.lat }, opts: { label: '插入点', color: '#e6a23c' } })
  }
  return specs
})
watch(pointMarkers, (specs) => mapRef.value?.setOverlays('points', specs), { deep: true })

// ---- 走廊宽度预览：拖动滑块时在地图上画虚线轮廓（几何与后端一致，纯本地计算） ----
function haversineM(a: [number, number], b: [number, number]): number {
  const R = 6371000
  const p1 = (a[1] * Math.PI) / 180
  const p2 = (b[1] * Math.PI) / 180
  const dp = p2 - p1
  const dl = ((b[0] - a[0]) * Math.PI) / 180
  const h = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)))
}
function bearingDeg(a: [number, number], b: [number, number]): number {
  const p1 = (a[1] * Math.PI) / 180
  const p2 = (b[1] * Math.PI) / 180
  const dl = ((b[0] - a[0]) * Math.PI) / 180
  const y = Math.sin(dl) * Math.cos(p2)
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl)
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360
}
function destinationPoint(o: [number, number], bearing: number, dist: number): [number, number] {
  const R = 6371000
  const d = dist / R
  const brg = (bearing * Math.PI) / 180
  const p1 = (o[1] * Math.PI) / 180
  const l1 = (o[0] * Math.PI) / 180
  const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(brg))
  const l2 = l1 + Math.atan2(Math.sin(brg) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2))
  return [((l2 * 180) / Math.PI + 540) % 360 - 180, (p2 * 180) / Math.PI]
}

/** 与后端同款的走廊边界轮廓（等弧长轴点 + 局部切向法向偏移 + 端部收尖） */
function corridorOutline(ratioPct: number): Array<{ lng: number; lat: number }> {
  if (origin.value?.lng == null || dest.value?.lng == null) return []
  const o: [number, number] = [origin.value.lng, origin.value.lat!]
  const dd: [number, number] = [dest.value.lng, dest.value.lat!]
  const path = (result.value?.baseline.path || []).map((p) => [p[0], p[1]] as [number, number])
  // 轴线 = [O] + 最优路线（无结果时直线）+ [D]，两端沿切向外扩 18%
  let axis = [o, ...path, dd].filter((p, i, arr) => i === 0 || haversineM(arr[i - 1], p) > 1)
  if (axis.length < 2) return []
  const cum: number[] = [0]
  for (let k = 1; k < axis.length; k++) cum.push(cum[k - 1] + haversineM(axis[k - 1], axis[k]))
  const total = cum[cum.length - 1]
  if (!(total > 0)) return []
  const margin = total * 0.18
  const head = destinationPoint(axis[0], bearingDeg(axis[0], axis[1]), -margin)
  const tail = destinationPoint(axis[axis.length - 1], bearingDeg(axis[axis.length - 2], axis[axis.length - 1]), margin)
  axis = [head, ...axis, tail]
  const cum2: number[] = [0]
  for (let k = 1; k < axis.length; k++) cum2.push(cum2[k - 1] + haversineM(axis[k - 1], axis[k]))
  const total2 = cum2[cum2.length - 1]
  const halfW = Math.max(1500, total * (ratioPct / 100))
  // 沿扩展轴线均匀取站点，向两侧法向偏移半宽，得到缓冲区轮廓
  const n = 48
  const stations: Array<[number, number]> = []
  for (let k = 0; k <= n; k++) {
    const s = (k / n) * total2
    let seg = 0
    while (seg < axis.length - 2 && cum2[seg + 1] < s) seg++
    const segLen = cum2[seg + 1] - cum2[seg]
    const f = segLen > 0 ? (s - cum2[seg]) / segLen : 0
    stations.push([
      axis[seg][0] + (axis[seg + 1][0] - axis[seg][0]) * f,
      axis[seg][1] + (axis[seg + 1][1] - axis[seg][1]) * f,
    ])
  }
  const brg = stations.map((_, k) =>
    bearingDeg(stations[Math.max(0, k - 1)], stations[Math.min(stations.length - 1, k + 1)]),
  )
  const loop: Array<{ lng: number; lat: number }> = []
  // 左侧起点→终点、右侧终点→起点，构成简单环（若两侧行进方向相同，
  // 首尾各出现一条全宽斜线，多边形自交，裁剪和填充都不可靠）
  const pushSide = (dir: 1 | -1) => {
    const n = stations.length
    for (let k = 0; k < n; k++) {
      const s = dir === -1 ? k : n - 1 - k
      const p = destinationPoint(stations[s], brg[s] + dir * 90, halfW)
      loop.push({ lng: p[0], lat: p[1] })
    }
  }
  // 端部圆帽：真缓冲区在轴线端点是半径 halfW 的半圆，不补帽两端会缺一大块。
  // 从本侧方位角 +90° 经「远离走廊」一侧扫到对侧（两端统一加 180°）
  const pushCap = (k: number, fromOff: number) => {
    const start = brg[k] + fromOff
    const steps = 12
    for (let s = 1; s < steps; s++) {
      const p = destinationPoint(stations[k], start + (180 * s) / steps, halfW)
      loop.push({ lng: p[0], lat: p[1] })
    }
  }
  pushSide(-1)
  pushCap(stations.length - 1, -90)
  pushSide(1)
  pushCap(0, 90)
  loop.push(loop[0])
  return loop
}

const previewSpecs = computed<OverlaySpec[]>(() => {
  if (origin.value?.lng == null || dest.value?.lng == null) return []
  // 已展示结果且宽度未改动时，色带本身就勾出了走廊，不再重复画预览
  if (result.value && Math.abs(corridorPct.value / 100 - result.value.params.corridor_ratio) < 0.005) return []
  const loop = corridorOutline(corridorPct.value)
  if (loop.length < 4) return []
  return [
    {
      kind: 'polyline',
      group: 'preview',
      id: 'corridor-preview',
      points: loop,
      opts: { color: '#909399', weight: 2, opacity: 0.8, dashArray: '6 6' },
    },
  ]
})

watch(previewSpecs, (specs) => mapRef.value?.setOverlays('preview', specs), { deep: true })

watch([origin, dest, departMode, departAt, policy, resolution, corridorPct, avoid], clearResult, { deep: true })
function clearResult() {
  if (syncing) return
  if (!result.value) return
  result.value = null
  currentId.value = null
  cachedHit.value = false
  picked.value = null
  hoverTip.value = null
  mapRef.value?.clearGroup('surface')
}

async function refreshHistory() {
  try {
    history.value = await listInsertContours()
  } catch {
    /* 历史加载失败不阻塞主流程 */
  }
}

async function run(force = false) {
  if (origin.value?.lng == null || origin.value?.lat == null || dest.value?.lng == null || dest.value?.lat == null) {
    ElMessage.warning('请设置起终点')
    return
  }
  running.value = true
  progress.value = 0
  try {
    const started = await startInsertContour({
      origin: { name: origin.value.name, lng: origin.value.lng, lat: origin.value.lat },
      dest: { name: dest.value.name, lng: dest.value.lng, lat: dest.value.lat },
      depart_at: departMode.value === 'custom' && departAt.value ? departAt.value : null,
      policy: policy.value,
      resolution: resolution.value,
      corridor_ratio: corridorPct.value / 100,
      avoid: { ...avoid.value },
      force,
    })
    let id: number | null = null
    if (started.cached && started.contour_id != null) {
      id = started.contour_id
      progress.value = 1
    } else if (started.job_id) {
      const r = await pollJob<{ contour_id: number }>(started.job_id, (p) => (progress.value = p))
      id = r.contour_id
    }
    if (id == null) throw new Error('未返回分析结果')
    await loadContour(id)
    cachedHit.value = started.cached
    await refreshHistory()
    ElMessage.success(started.cached ? '命中缓存，秒开（零请求）' : '分析完成')
  } catch (err: any) {
    ElMessage.error(err.message || '分析失败')
  } finally {
    running.value = false
  }
}

/** 载入一份存量的等值线结果并同步表单（不触发清空）。 */
async function loadContour(id: number) {
  const full = await getInsertContour(id)
  syncing = true
  try {
    const r = full.result
    currentId.value = id
    origin.value = { name: full.origin_name || '起点', lng: full.origin_lng, lat: full.origin_lat }
    dest.value = { name: full.dest_name || '终点', lng: full.dest_lng, lat: full.dest_lat }
    policy.value = r.params.policy
    resolution.value = r.params.resolution
    corridorPct.value = Math.round(r.params.corridor_ratio * 100)
    if (r.params.depart_at) {
      departMode.value = 'custom'
      departAt.value = r.params.depart_at
    } else {
      departMode.value = 'now'
    }
    result.value = r
    METRIC_KEYS.forEach((m) => syncLevelForm(m, r.params.levels?.[m] || []))
    await nextTick()
  } finally {
    syncing = false
  }
  picked.value = null
  hoverTip.value = null
  drawResult()
}

async function recompute(id: number) {
  running.value = true
  progress.value = 0
  try {
    const { job_id } = await recomputeInsertContour(id)
    await pollJob(job_id, (p) => (progress.value = p))
    await loadContour(id)
    cachedHit.value = false
    await refreshHistory()
    ElMessage.success('已重新采样（绕过缓存）')
  } catch (err: any) {
    ElMessage.error(err.message || '重算失败')
  } finally {
    running.value = false
  }
}

function recomputeCurrent() {
  if (currentId.value != null) recompute(currentId.value)
}

/** 调整等值线阈值后重绘：从已存网格重建，零 API 成本。 */
async function applyLevels() {
  if (!result.value || currentId.value == null) return
  const metric = displayMetric.value
  try {
    const full = await recontourInsertContour(currentId.value, { [metric]: levelValues(metric) })
    result.value = full.result
    picked.value = null
    hoverTip.value = null
    renderSurface()
    mapRef.value?.clearGroup('points')
    mapRef.value?.setOverlays('points', pointMarkers.value)
    ElMessage.success(`等值线已按新阈值重绘（${METRIC_META[metric].label}，零 API 成本）`)
  } catch (err: any) {
    ElMessage.error(err.message || '重绘失败')
  }
}

async function removeContour(id: number) {
  await ElMessageBox.confirm('删除该历史分析？', '确认', { type: 'warning' })
  await deleteInsertContour(id)
  if (currentId.value === id) {
    result.value = null
    currentId.value = null
    cachedHit.value = false
    picked.value = null
    mapRef.value?.clearGroup('surface')
    mapRef.value?.clearGroup('route')
  }
  await refreshHistory()
}

// ---- 颜色：在调色板锚点间插值 ----
function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '')
  const n = parseInt(h.length === 3 ? h.split('').map((c) => c + c).join('') : h, 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}
function rgbToHex(r: number, g: number, b: number): string {
  return `#${[r, g, b].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('')}`
}
function rampColor(metric: ContourMetricKey, t: number): string {
  const palette = METRIC_META[metric].palette
  const x = Math.min(1, Math.max(0, t)) * (palette.length - 1)
  const i = Math.min(palette.length - 2, Math.floor(x))
  const f = x - i
  const a = hexToRgb(palette[i])
  const b = hexToRgb(palette[i + 1])
  return rgbToHex(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)
}
/** 射线法：判断点是否在环内（用于同档内环挖空判定） */
function pointInRing(pt: [number, number], ring: Array<[number, number]>): boolean {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i]
    const [xj, yj] = ring[j]
    if (yi > pt[1] !== yj > pt[1] && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi) {
      inside = !inside
    }
  }
  return inside
}

/** 环 A 是否嵌套在环 B 内：多数顶点落在 B 内即算。
 * 平滑会在走廊边界的值断崖附近产生少量嵌套违例环，单看首顶点会误判归属 */
function ringInsideRing(ring: Array<[number, number]>, outer: Array<[number, number]>): boolean {
  let inside = 0
  for (const p of ring) {
    if (pointInRing(p, outer)) inside++
  }
  return inside * 2 > ring.length
}

function ringArea(ring: Array<[number, number]>): number {
  let s = 0
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    s += (ring[j][0] + ring[i][0]) * (ring[j][1] - ring[i][1])
  }
  return Math.abs(s / 2)
}

/** 色带颜色：谷区占最绿的 0 档，各档位色从 1/n 起向红端铺开，避免与谷区同色 */
function bandColor(metric: ContourMetricKey, i: number, n: number): string {
  return rampColor(metric, n <= 1 ? 1 : (i + 1) / n)
}
/** 谷区（低于最低档，近乎顺路）专用：色带最绿一档 */
function valleyColor(metric: ContourMetricKey): string {
  return rampColor(metric, 0)
}

/** 各指标标注的放射方向：与可达性一致，左右交错减少压字 */
const LABEL_BEARING: Record<ContourMetricKey, number> = { time: 135, distance: 45, cost: 315 }

/** 取环上靠近指定方位角的顶点放标注：相邻档标注左右交错排开 */
function pickLabelPoint(ring: Array<[number, number]>, clng: number, clat: number, target: number): [number, number] {
  let best = ring[0]
  let bestScore = Infinity
  const cosLat = Math.cos((clat * Math.PI) / 180)
  for (const p of ring) {
    const dx = (p[0] - clng) * cosLat
    const dy = p[1] - clat
    const ang = (Math.atan2(dx, dy) * 180) / Math.PI
    const diff = Math.abs(((ang + 360) % 360) - target)
    const score = Math.min(diff, 360 - diff)
    if (score < bestScore) {
      bestScore = score
      best = p
    }
  }
  return best
}

/**
 * 分层设色等高线：全局嵌套森林算法。
 * 所有档位的环建一棵包含树（父 = 面积最小且多数顶点包含它的环），
 * 每个环的色带圈 = 本环内部挖去直接子环 —— 任意位置恰被「最深祖先环」
 * 一层覆盖，不叠色、不依赖环的嵌套是否规整。
 * 环的档位沿祖先链判定：进入 high 环（内侧 ≥ 档位值）升到该档，
 * 进入 low 环（内侧 < 档位值，凹陷）降到该档之下（-1 = 谷区近乎顺路）。
 * side 由后端按平滑场采样标注；旧数据无标注时回退为原始网格就近采样。
 * 谷区（近乎顺路）由 low 环自身的填色呈现，不再铺底：走廊偏移轮廓在
 * 轴线回折处会自交，铺底层在边界/回折区会多涂不该涂的区域。
 */
interface RingNode {
  ring: [number, number][]
  levelIdx: number
  side: 'high' | 'low'
  area: number
  parent: number
  depth: number
  band: number
}

/** 环内代表点：质心优先（鞋形公式），形状怪异质心落环外时依次退化为
 * 顶点均值、质心-顶点连线中点。与后端 _ring_side 同一套候选逻辑 */
function ringInteriorPoint(ring: [number, number][]): [number, number] | null {
  const n = ring.length
  let area2 = 0
  let sx = 0
  let sy = 0
  for (let i = 0; i < n; i++) {
    const cross = ring[i][0] * ring[i - 1][1] - ring[i - 1][0] * ring[i][1]
    area2 += cross
    sx += (ring[i][0] + ring[i - 1][0]) * cross
    sy += (ring[i][1] + ring[i - 1][1]) * cross
  }
  const centroid: [number, number] = Math.abs(area2) > 1e-18 ? [sx / (3 * area2), sy / (3 * area2)] : ring[0]
  const vx = ring.reduce((acc, p) => acc + p[0], 0) / n
  const vy = ring.reduce((acc, p) => acc + p[1], 0) / n
  const step = Math.max(1, Math.floor(n / 8))
  const candidates: Array<[number, number]> = [centroid, [vx, vy]]
  for (let k = 0; k < n; k += step) {
    candidates.push([(centroid[0] + ring[k][0]) / 2, (centroid[1] + ring[k][1]) / 2])
  }
  for (const pt of candidates) {
    if (pointInRing(pt, ring)) return pt
  }
  return null
}

function ringSideOf(metric: ContourMetricKey, item: ContourItem, idx: number): 'high' | 'low' {
  if (item.sides && item.sides.length === item.rings.length) return item.sides[idx]
  const r = result.value
  if (!r) return 'high'
  // 兜底：无后端标注的旧存量数据，取环内代表点就近采样原始网格。
  // 不能用环顶点采样——贴着走廊边界的悬崖环顶点附近是 padding 值，
  // 会把整个高值区误判成低值区涂成谷区绿
  const ring = item.rings[idx]
  const pt = ringInteriorPoint(ring)
  if (!pt) return 'high'
  const delta = r.grid.delta[metric]
  const pos = r.grid.positions
  const clat = Math.cos((pt[1] * Math.PI) / 180)
  let best = delta[0][0]
  let bestD = Infinity
  for (let j = 0; j < pos.length; j++) {
    for (let i = 0; i < pos[j].length; i++) {
      const d = (pos[j][i][0] - pt[0]) ** 2 * clat + (pos[j][i][1] - pt[1]) ** 2
      if (d < bestD) {
        bestD = d
        best = delta[j][i]
      }
    }
  }
  return best >= item.level ? 'high' : 'low'
}

function bandSpecs(): OverlaySpec[] {
  if (!result.value) return []
  const metric = displayMetric.value
  const items = [...(result.value.contours[`${metric}_contours`] ?? [])].sort((a, b) => a.level - b.level)
  if (!items.length) return []
  const cx = (result.value.origin.lng + result.value.dest.lng) / 2
  const cy = (result.value.origin.lat + result.value.dest.lat) / 2
  const n = items.length

  const nodes: RingNode[] = []
  items.forEach((item, li) => {
    item.rings.forEach((ring, ri) => {
      if (ring.length < 4) return
      nodes.push({
        ring, levelIdx: li, side: ringSideOf(metric, item, ri),
        area: ringArea(ring), parent: -1, depth: 0, band: -1,
      })
    })
  })
  // 父环 = 面积更大、多数顶点包含它、且面积最小的环
  for (let i = 0; i < nodes.length; i++) {
    let best = -1
    let bestArea = Infinity
    for (let j = 0; j < nodes.length; j++) {
      if (j !== i && nodes[j].area > nodes[i].area && nodes[j].area < bestArea && ringInsideRing(nodes[i].ring, nodes[j].ring)) {
        best = j
        bestArea = nodes[j].area
      }
    }
    nodes[i].parent = best
  }
  const childrenOf: number[][] = nodes.map(() => [])
  nodes.forEach((nd, i) => {
    if (nd.parent >= 0) childrenOf[nd.parent].push(i)
  })
  const chainOf = (i: number): number[] => {
    const c: number[] = []
    for (let k = i; k >= 0; k = nodes[k].parent) c.push(k)
    return c.reverse()
  }
  for (let i = 0; i < nodes.length; i++) {
    const chain = chainOf(i)
    nodes[i].depth = chain.length - 1
    let band = -1
    for (const k of chain) {
      band = nodes[k].side === 'high' ? nodes[k].levelIdx : nodes[k].levelIdx - 1
    }
    nodes[i].band = band
  }

  const specs: OverlaySpec[] = []
  // 逐环填色（浅层先画）：本环挖去直接子环，任意位置只被最深环覆盖。
  // 谷区（近乎顺路）= band 为 -1 的 low 环填色，无需铺底层
  const order = nodes.map((_, i) => i).sort((a, b) => nodes[a].depth - nodes[b].depth)
  order.forEach((ni, oi) => {
    const nd = nodes[ni]
    const color = nd.band < 0 ? valleyColor(metric) : bandColor(metric, nd.band, n)
    specs.push({
      kind: 'polygon',
      group: 'surface',
      id: `band-${metric}-${items[nd.levelIdx].level}-${oi}`,
      points: nd.ring.map(([lng, lat]) => ({ lng, lat })),
      holes: childrenOf[ni].map((c) => nodes[c].ring.map(([lng, lat]) => ({ lng, lat }))),
      opts: { color, fillColor: color, fillOpacity: 0.3, weight: 1.2, opacity: 0.55 },
    })
  })
  // 数值标注：每档取面积最大的环，沿指标专属方向摆放，相邻档左右交错
  items.forEach((item, i) => {
    const labelRing = [...item.rings].sort((a, b) => ringArea(b) - ringArea(a))[0]
    if (labelRing && labelRing.length >= 4) {
      const bearing = LABEL_BEARING[metric] + (i % 2 === 0 ? -14 : 14)
      const [lng, lat] = pickLabelPoint(labelRing, cx, cy, bearing)
      specs.push({
        kind: 'label',
        group: 'surface',
        id: `iso-lbl-${metric}-${item.level}`,
        pos: { lng, lat },
        opts: { text: fmtLevel(metric, item.level), color: bandColor(metric, i, n) },
      })
    }
  })
  return specs
}

/** 色带 + 档位标注 + 直达路线合并为一个图层组，只触发一次全量重建。 */
function surfaceSpecs(): OverlaySpec[] {
  if (!result.value) return []
  const specs: OverlaySpec[] = [...bandSpecs()]
  const b = result.value.baseline
  if (b.path.length > 1) {
    const pts = b.path.map(([lng, lat]) => ({ lng, lat }))
    specs.push({ kind: 'polyline', group: 'route', id: 'base-casing', points: pts, opts: { color: '#ffffff', weight: 7, opacity: 0.9 } })
    specs.push({ kind: 'polyline', group: 'route', id: 'base', points: pts, opts: { color: '#2563eb', weight: 4, opacity: 0.95 } })
  }
  return specs
}

function renderSurface() {
  mapRef.value?.setOverlays('surface', surfaceSpecs())
}

function drawResult() {
  if (!result.value) return
  renderSurface()
  // 色带后加，会盖住先注册的点位；重排一次让起终点与选中标记回到最上层
  mapRef.value?.clearGroup('points')
  mapRef.value?.setOverlays('points', pointMarkers.value)
  // 视野：起终点 + 网格四角
  const pos = result.value.grid.positions
  const corners = [pos[0][0], pos[0][pos[0].length - 1], pos[pos.length - 1][0], pos[pos.length - 1][pos[0].length - 1]]
  const fit = [
    { lng: result.value.origin.lng, lat: result.value.origin.lat },
    { lng: result.value.dest.lng, lat: result.value.dest.lat },
    ...corners.map(([lng, lat]) => ({ lng, lat })),
  ]
  setTimeout(() => mapRef.value?.fitPoints(fit), 100)
}

watch(displayMetric, (m) => {
  localStorage.setItem(DISPLAY_KEY, m)
  hoverTip.value = null
  if (result.value) renderSurface()
})

// ---- 地图交互：悬停读数 / 点选插入点 ----
function onMapClick(lng: number, lat: number) {
  if (!result.value) return
  // 只在走廊内生效，与悬停读数的范围一致
  if (!inCorridor(lng, lat)) return
  const delta = {} as Record<ContourMetricKey, number>
  for (const m of METRIC_KEYS) {
    const v = sampleAt(lng, lat, m)
    if (v == null) return
    delta[m] = v
  }
  picked.value = { lng, lat, delta }
}

/** 光标值落在哪一档区间，并取该色带的颜色（与地图色带同色） */
function describeBand(metric: ContourMetricKey, value: number): { text: string; color: string } {
  const levels = displayedLevels(metric)
  const label = METRIC_META[metric].label
  const approx = fmtDelta(metric, value)
  if (!levels.length) return { text: `${label} ${approx}`, color: '#909399' }
  const n = levels.length
  if (value < levels[0]) {
    return { text: `${label} ≤ ${fmtLevel(metric, levels[0])}（近乎顺路，约 ${approx}）`, color: valleyColor(metric) }
  }
  for (let k = 1; k < n; k++) {
    if (value < levels[k]) {
      return {
        text: `${label} ${fmtLevel(metric, levels[k - 1])} ~ ${fmtLevel(metric, levels[k])}（约 ${approx}）`,
        color: bandColor(metric, k - 1, n),
      }
    }
  }
  return { text: `${label} > ${fmtLevel(metric, levels[n - 1])}（约 ${approx}）`, color: bandColor(metric, n - 1, n) }
}

function onHover(pos: { lng: number; lat: number }, pixel: { x: number; y: number }) {
  if (!result.value) return
  // 走廊外（含网格 bbox 内未采样区）不显示读数
  if (!inCorridor(pos.lng, pos.lat)) {
    hoverTip.value = null
    return
  }
  const v = sampleAt(pos.lng, pos.lat, displayMetric.value)
  if (v == null) {
    hoverTip.value = null
    return
  }
  hoverTip.value = {
    x: pixel.x,
    y: pixel.y,
    flip: (document.querySelector('.map-box')?.clientWidth ?? 0) - pixel.x < 280,
    items: [describeBand(displayMetric.value, v)],
  }
}

// ---- 悬停取值：与色带同源 ----
// 色带画的是「已存网格 加密+平滑」后的场，悬停读数必须取同一字段，
// 否则噪声大的场里最近采样点与脚下的色带能差出好几档。
// 复刻后端 insert_contour 的 Catmull-Rom 加密 + 二项式平滑，纯本地计算。

interface SmoothGrid {
  lats: number[]
  lngs: number[]
  vals: number[][]
}

const smoothCache: Partial<Record<ContourMetricKey, SmoothGrid>> = {}
let smoothCacheResult: InsertContourResult | null = null

function crAt(p0: number, p1: number, p2: number, p3: number, t: number): number {
  return p1 + 0.5 * t * (p2 - p0 + t * (2 * p0 - 5 * p1 + 4 * p2 - p3 + t * (3 * (p1 - p2) + p3 - p2)))
}

function smoothFactor(rows: number, cols: number): number {
  const span = Math.max(rows, cols) - 1
  if (span <= 0) return 2
  return Math.max(2, Math.min(18, Math.round(140 / span)))
}

function upsampleValues(values: number[][], factor: number): number[][] {
  const rows = values.length
  const cols = rows ? values[0].length : 0
  if (rows < 2 || cols < 2) return values
  const newRows = (rows - 1) * factor + 1
  const newCols = (cols - 1) * factor + 1
  const at = (j: number, i: number) => values[Math.min(rows - 1, Math.max(0, j))][Math.min(cols - 1, Math.max(0, i))]
  const out: number[][] = []
  for (let jj = 0; jj < newRows; jj++) {
    const fj = jj / factor
    const j0 = Math.min(rows - 1, Math.floor(fj))
    const wj = fj - j0
    const rowVals: number[] = []
    for (let ii = 0; ii < newCols; ii++) {
      const fi = ii / factor
      const i0 = Math.min(cols - 1, Math.floor(fi))
      const wi = fi - i0
      const colVals = [-1, 0, 1, 2].map((m) =>
        crAt(at(j0 + m, i0 - 1), at(j0 + m, i0), at(j0 + m, i0 + 1), at(j0 + m, i0 + 2), wi),
      )
      rowVals.push(crAt(colVals[0], colVals[1], colVals[2], colVals[3], wj))
    }
    out.push(rowVals)
  }
  return out
}

function denseSmooth(values: number[][], passes = 2): number[][] {
  let out = values
  for (let p = 0; p < passes; p++) {
    const rows = out.length
    const cols = rows ? out[0].length : 0
    if (rows < 3 || cols < 3) return out
    const nxt: number[][] = []
    for (let j = 0; j < rows; j++) {
      const row: number[] = []
      for (let i = 0; i < cols; i++) {
        let acc = 0
        let wsum = 0
        for (let dj = -1; dj <= 1; dj++) {
          const wj = dj === 0 ? 1 : 2
          for (let di = -1; di <= 1; di++) {
            const wi = di === 0 ? 1 : 2
            acc += out[Math.min(rows - 1, Math.max(0, j + dj))][Math.min(cols - 1, Math.max(0, i + di))] * wi * wj
            wsum += wi * wj
          }
        }
        row.push(acc / wsum)
      }
      nxt.push(row)
    }
    out = nxt
  }
  return out
}

// ---- 走廊内判定：点到「扩展轴线」的距离 ≤ 半宽，与后端 _build_corridor 同款 ----
// 不用偏移轮廓多边形判定：轴线回折时偏移轮廓会自交，点归属不可靠
interface AxisGeom {
  center: [number, number]
  pts: Array<[number, number]>
  halfW: number
}
let axisCache: { result: InsertContourResult; geom: AxisGeom } | null = null

function axisGeom(): AxisGeom | null {
  const r = result.value
  if (!r) return null
  if (axisCache && axisCache.result === r) return axisCache.geom
  const o: [number, number] = [r.origin.lng, r.origin.lat]
  const d: [number, number] = [r.dest.lng, r.dest.lat]
  const dedupe = [o, ...(r.baseline.path.map((p) => [p[0], p[1]] as [number, number])), d].filter(
    (p, i, arr) => i === 0 || haversineM(arr[i - 1], p) > 1,
  )
  if (dedupe.length < 2) return null
  const cum: number[] = [0]
  for (let k = 1; k < dedupe.length; k++) cum.push(cum[k - 1] + haversineM(dedupe[k - 1], dedupe[k]))
  const total = cum[cum.length - 1]
  const margin = total * (r.params.margin_ratio ?? 0.18)
  const ext = [...dedupe]
  if (margin > 0) {
    const head = destinationPoint(dedupe[0], bearingDeg(dedupe[0], dedupe[1]), -margin)
    const tail = destinationPoint(
      dedupe[dedupe.length - 1],
      bearingDeg(dedupe[dedupe.length - 2], dedupe[dedupe.length - 1]),
      margin,
    )
    ext.unshift(head)
    ext.push(tail)
  }
  const center = ext[Math.floor(ext.length / 2)]
  const coslat = Math.cos((center[1] * Math.PI) / 180)
  const pts = ext.map(
    (p) => [(p[0] - center[0]) * coslat * 110540, (p[1] - center[1]) * 110540] as [number, number],
  )
  const geom: AxisGeom = {
    center,
    pts,
    halfW: r.params.half_w_m ?? Math.max(1500, total * (r.params.corridor_ratio ?? 0.35)),
  }
  axisCache = { result: r, geom }
  return geom
}

function inCorridor(lng: number, lat: number): boolean {
  const g = axisGeom()
  if (!g) return false
  const coslat = Math.cos((g.center[1] * Math.PI) / 180)
  const px = (lng - g.center[0]) * coslat * 110540
  const py = (lat - g.center[1]) * 110540
  let best = Infinity
  for (let k = 0; k < g.pts.length - 1; k++) {
    const ax = g.pts[k][0]
    const ay = g.pts[k][1]
    const bx = g.pts[k + 1][0]
    const by = g.pts[k + 1][1]
    const dx = bx - ax
    const dy = by - ay
    const norm = dx * dx + dy * dy
    const t = norm === 0 ? 0 : Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / norm))
    const d2 = (px - ax - dx * t) ** 2 + (py - ay - dy * t) ** 2
    if (d2 < best) best = d2
  }
  return Math.sqrt(best) <= g.halfW
}

function smoothedGrid(metric: ContourMetricKey): SmoothGrid | null {
  const r = result.value
  if (!r) return null
  if (smoothCacheResult !== r) {
    Object.keys(smoothCache).forEach((k) => delete smoothCache[k as ContourMetricKey])
    smoothCacheResult = r
  }
  const hit = smoothCache[metric]
  if (hit) return hit
  const delta = r.grid.delta[metric]
  const pos = r.grid.positions
  const rows = delta.length
  const cols = rows ? delta[0].length : 0
  if (rows < 2 || cols < 2) return null
  const factor = smoothFactor(rows, cols)
  const vals = denseSmooth(upsampleValues(delta, factor))
  // 坐标轴也要展开到加密网格（网格经纬度规则：行随纬度递增、列随经度递增）
  const rawLats = pos.map((row) => row[0][1])
  const rawLngs = pos[0].map((p) => p[0])
  const axis = (raw: number[], count0: number): number[] => {
    const n0 = raw.length
    const out: number[] = []
    for (let jj = 0; jj < (count0 - 1) * factor + 1; jj++) {
      const fj = Math.min(jj / factor, n0 - 1)
      const k0 = Math.min(n0 - 1, Math.floor(fj))
      const k1 = Math.min(n0 - 1, k0 + 1)
      out.push(raw[k0] + (raw[k1] - raw[k0]) * (fj - k0))
    }
    return out
  }
  const g: SmoothGrid = { lats: axis(rawLats, rows), lngs: axis(rawLngs, cols), vals }
  smoothCache[metric] = g
  return g
}

/** 光标处的平滑场值（与色带同一数据源）；网格范围外返回 null */
function sampleAt(lng: number, lat: number, metric: ContourMetricKey): number | null {
  const g = smoothedGrid(metric)
  if (!g) return null
  const locate = (arr: number[], v: number): number => {
    if (v <= arr[0] || v >= arr[arr.length - 1]) return -1
    let lo = 0
    let hi = arr.length - 1
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1
      if (arr[mid] <= v) lo = mid
      else hi = mid
    }
    return lo
  }
  const j0 = locate(g.lats, lat)
  const i0 = locate(g.lngs, lng)
  if (j0 < 0 || i0 < 0) return null
  const fy = (lat - g.lats[j0]) / (g.lats[j0 + 1] - g.lats[j0])
  const fx = (lng - g.lngs[i0]) / (g.lngs[i0 + 1] - g.lngs[i0])
  return (
    g.vals[j0][i0] * (1 - fx) * (1 - fy) +
    g.vals[j0][i0 + 1] * fx * (1 - fy) +
    g.vals[j0 + 1][i0] * (1 - fx) * fy +
    g.vals[j0 + 1][i0 + 1] * fx * fy
  )
}

function clearPick() {
  picked.value = null
}

// ---- 图例：离散色带（与地图分层设色一致） ----
const bandLegend = computed(() => {
  const levels = displayedLevels(displayMetric.value)
  if (!levels.length) return []
  const metric = displayMetric.value
  const fmt = (v: number) => fmtLevel(metric, v)
  const rows: Array<{ color: string; label: string }> = [
    { color: valleyColor(metric), label: `< ${fmt(levels[0])}（近乎顺路）` },
  ]
  levels.forEach((lv, i) => {
    const label = i < levels.length - 1 ? `${fmt(lv)} ~ ${fmt(levels[i + 1])}` : `≥ ${fmt(lv)}`
    rows.push({ color: bandColor(metric, i, levels.length), label })
  })
  return rows
})

// ---- 在「插入行程」中查看该点 ----
function openInInsert() {
  if (!picked.value || !result.value) return
  const q: Record<string, string> = {
    olng: String(result.value.origin.lng),
    olat: String(result.value.origin.lat),
    dlng: String(result.value.dest.lng),
    dlat: String(result.value.dest.lat),
    wlng: String(picked.value.lng),
    wlat: String(picked.value.lat),
  }
  if (origin.value?.name) q.oname = origin.value.name
  if (dest.value?.name) q.dname = dest.value.name
  router.push({ path: '/insert', query: q })
}
</script>

<template>
  <div class="view-shell">
    <div class="view-side">
      <div class="card">
        <h3 class="card-title">起终点行程</h3>
        <PlacePicker v-model="origin" label="起点" placeholder="起点（默认家）" />
        <PlacePicker v-model="dest" label="终点" placeholder="终点（默认公司）" />
        <div class="field-row">
          <span class="field-label">出发时间</span>
          <el-radio-group v-model="departMode" size="small">
            <el-radio-button value="now">现在</el-radio-button>
            <el-radio-button value="custom">指定</el-radio-button>
          </el-radio-group>
          <el-date-picker
            v-if="departMode === 'custom'"
            v-model="departAt"
            type="datetime"
            size="small"
            value-format="YYYY-MM-DDTHH:mm:ss"
            style="flex: 1"
          />
        </div>
        <div class="field-row">
          <span class="field-label">优先策略</span>
          <el-radio-group v-model="policy" size="small">
            <el-radio-button v-for="(label, key) in POLICY_LABELS" :key="key" :value="key">{{ label }}</el-radio-button>
          </el-radio-group>
        </div>
        <div class="field-row">
          <span class="field-label">采样密度</span>
          <el-radio-group v-model="resolution" size="small">
            <el-radio-button value="coarse">粗</el-radio-button>
            <el-radio-button value="medium">中</el-radio-button>
            <el-radio-button value="fine">细</el-radio-button>
          </el-radio-group>
          <span class="hint-text" style="margin-left: auto">{{ resInfo.label }} · {{ resInfo.count }} 点</span>
        </div>
        <div class="field-row">
          <span class="field-label">走廊宽度</span>
          <el-slider v-model="corridorPct" :min="10" :max="60" :step="5" size="small" :show-tooltip="false" style="flex: 1; margin-right: 8px" />
          <span class="hint-text">{{ corridorPct }}%</span>
        </div>
        <div class="hint-text" style="margin: -2px 0 8px 88px">
          以最优驾车路线为轴，两侧各扩展路线长度的 {{ corridorPct }}%（地图虚线为预览）
        </div>
        <RouteAvoidOptions v-model="avoid" />
        <el-button type="primary" style="width: 100%" :icon="Position" :loading="running" :disabled="!canRun" @click="run()">
          分析插入代价
        </el-button>
        <div class="hint-text" style="margin-top: 4px">相同起终点/策略/采样密度/走廊/出发时段/避让会命中缓存，秒开且零请求</div>
        <div v-if="running" style="margin-top: 8px">
          <el-progress :percentage="Math.round(progress * 100)" :stroke-width="8" />
          <div class="hint-text" style="margin-top: 4px">约 {{ estCalls }} 次路径规划（每个采样点 2 段）</div>
        </div>
      </div>

      <div v-if="result" class="card">
        <h3 class="card-title">原计划直达</h3>
        <div class="base-grid">
          <div><span class="hint-text">路程</span><b>{{ fmtDistance(result.baseline.distance_m) }}</b></div>
          <div><span class="hint-text">耗时</span><b>{{ fmtDuration(result.baseline.duration_s) }}</b></div>
          <div><span class="hint-text">成本</span><b>{{ fmtMoney(result.baseline.cost_yuan) }}</b></div>
        </div>
        <div class="hint-text" style="margin-top: 6px">
          {{ result.provider === 'mock' ? '演示数据' : `数据源 ${result.provider}` }} · 采样成功率 {{ Math.round(result.ok_rate * 100) }}%
          <el-tag v-if="cachedHit" size="small" type="success" style="margin-left: 6px">缓存命中</el-tag>
        </div>
        <el-button
          size="small"
          style="width: 100%; margin-top: 8px"
          :icon="RefreshRight"
          :loading="running"
          :disabled="currentId == null"
          @click="recomputeCurrent"
        >
          显式重算（绕过缓存，重新调 API）
        </el-button>
      </div>

      <div v-if="result" class="card">
        <h3 class="card-title">显示指标与等值线阈值</h3>
        <el-radio-group v-model="displayMetric" size="small" class="metric-radio">
          <el-radio-button v-for="m in METRIC_KEYS" :key="m" :value="m">{{ METRIC_META[m].label }}</el-radio-button>
        </el-radio-group>
        <div class="metric-block">
          <div class="metric-head">
            <span class="metric-cap">最大</span>
            <el-input-number
              v-model="levelCfg[displayMetric].max"
              size="small"
              :min="2"
              :max="LEVEL_MAX_LIMIT[displayMetric]"
              :step="1"
              controls-position="right"
              style="width: 88px"
            />
            <span class="hint-text">{{ METRIC_META[displayMetric].unit }}</span>
          </div>
          <div class="metric-step">
            <span class="metric-step-label">分度</span>
            <el-slider
              v-model="levelCfg[displayMetric].step"
              :min="1"
              :max="Math.max(2, levelCfg[displayMetric].max)"
              size="small"
              :show-tooltip="false"
              style="flex: 1; margin: 0 8px"
            />
            <span class="hint-text">
              {{ levelCfg[displayMetric].step }} {{ METRIC_META[displayMetric].unit }} · {{ levelSteps(displayMetric).length }} 档
            </span>
          </div>
        </div>
        <div class="hint-text" style="margin: 0 0 8px">调整后点下方按钮重绘，不会重新请求服务商。</div>
        <el-button size="small" style="width: 100%" :disabled="currentId == null" @click="applyLevels">
          应用阈值（从已存网格重绘，零成本）
        </el-button>
        <div class="band-legend" style="margin-top: 10px">
          <div v-for="(row, i) in bandLegend" :key="i" class="band-row">
            <span class="band-swatch" :class="{ hollow: !row.color || row.color === 'transparent' }" :style="{ background: row.color }"></span>
            <span>{{ row.label }}</span>
          </div>
          <div v-if="!bandLegend.length" class="hint-text">（代价过于均匀，无分层色带）</div>
        </div>
        <div class="hint-text" style="margin-top: 6px">
          色带越暖、层数越深表示插入代价越高；最绿的谷区近乎顺路。蓝色实线为直达路线。
        </div>
      </div>

      <div v-if="picked" class="card">
        <div style="display: flex; justify-content: space-between; align-items: center">
          <h3 class="card-title" style="margin: 0">选中插入点</h3>
          <el-button size="small" text :icon="Delete" @click="clearPick">清除</el-button>
        </div>
        <div class="hint-text" style="margin-bottom: 6px">{{ picked.lng.toFixed(5) }}, {{ picked.lat.toFixed(5) }}</div>
        <div class="hint-text" style="margin-bottom: 6px">数值为已存网格在此点的插值估算，与色带同源；实际花费以「插入行程」计算为准</div>
        <div class="compare-grid">
          <div class="cmp-row head">
            <span></span><span>直达</span><span>插入后</span><span>变化</span>
          </div>
          <div class="cmp-row">
            <span>路程</span>
            <span>{{ fmtDistance(result!.baseline.distance_m) }}</span>
            <span>{{ fmtDistance(result!.baseline.distance_m + picked.delta.distance) }}</span>
            <span class="neg">{{ fmtSigned(picked.delta.distance / 1000, 1) }} km</span>
          </div>
          <div class="cmp-row">
            <span>耗时</span>
            <span>{{ fmtDuration(result!.baseline.duration_s) }}</span>
            <span>{{ fmtDuration(result!.baseline.duration_s + picked.delta.time) }}</span>
            <span class="neg">{{ fmtSigned(picked.delta.time / 60, 0) }} 分</span>
          </div>
          <div class="cmp-row">
            <span>成本</span>
            <span>{{ fmtMoney(result!.baseline.cost_yuan) }}</span>
            <span>{{ fmtMoney(result!.baseline.cost_yuan + picked.delta.cost) }}</span>
            <span class="neg">{{ fmtSigned(picked.delta.cost, 1) }} 元</span>
          </div>
        </div>
        <el-button size="small" style="width: 100%; margin-top: 8px" @click="openInInsert">
          在「插入行程」中查看该点
        </el-button>
      </div>

      <div class="card">
        <h3 class="card-title">历史分析（已持久化，秒开）</h3>
        <el-empty v-if="history.length === 0" description="暂无" :image-size="56" />
        <div
          v-for="h in history"
          :key="h.id"
          class="history-item"
          :class="{ active: currentId === h.id }"
          @click="loadContour(h.id)"
        >
          <div class="history-label">{{ h.label }}</div>
          <div class="history-meta">
            {{ h.provider }} · {{ h.ok_rate != null ? `采样 ${Math.round(h.ok_rate * 100)}%` : '' }}
            {{ h.duration_ms ? `· ${(h.duration_ms / 1000).toFixed(1)}s` : '' }} · {{ h.computed_at?.slice(0, 16).replace('T', ' ') }}
          </div>
          <div class="history-actions">
            <el-button size="small" text type="primary" :icon="RefreshRight" @click.stop="recompute(h.id)">重算</el-button>
            <el-button size="small" text type="danger" :icon="Delete" @click.stop="removeContour(h.id)" />
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef">
      <div v-if="!result" class="map-tip">
        设置起终点后点击「分析插入代价」。地图将以最优路线为轴展开走廊，用等高线分层显示插入该点相对直达的额外代价。
      </div>
      <div v-else class="map-tip">
        <b>{{ METRIC_META[displayMetric].label }}</b> 等高线
        <span class="muted"> · 悬停读数，点击选定插入点（走廊内生效）</span>
      </div>
      <div
        v-if="hoverTip"
        class="hover-tip"
        :class="{ 'hover-tip-left': hoverTip.flip }"
        :style="{ left: `${hoverTip.x}px`, top: `${hoverTip.y}px` }"
      >
        <div v-for="(it, i) in hoverTip.items" :key="i" class="hover-item">
          <span class="hover-dot" :style="{ background: it.color }"></span>
          <span>{{ it.text }}</span>
        </div>
      </div>
      <div v-if="result" class="legend">
        <div class="legend-title">{{ METRIC_META[displayMetric].label }}</div>
        <div v-for="(row, i) in bandLegend" :key="i" class="legend-item">
          <span
            class="legend-swatch band-swatch"
            :class="{ hollow: !row.color || row.color === 'transparent' }"
            :style="{ background: row.color }"
          ></span>
          {{ row.label }}
        </div>
        <div class="legend-item" style="margin-top: 6px">
          <span class="legend-swatch" style="background: #2563eb"></span> 直达路线
        </div>
      </div>
    </MapContainer>
  </div>
</template>

<style scoped>
.hint-text { font-size: 12px; color: var(--el-text-color-secondary); white-space: nowrap; }
.base-grid { display: flex; gap: 8px; }
.base-grid > div { flex: 1; display: flex; flex-direction: column; gap: 2px; background: var(--el-fill-color-light); border-radius: 4px; padding: 6px 8px; font-size: 13px; }
.metric-radio { display: flex; margin-bottom: 8px; }
.metric-radio :deep(.el-radio-button) { flex: 1; }
.metric-radio :deep(.el-radio-button__inner) { width: 100%; padding: 6px 4px; }
.band-legend { margin: 2px 0 8px; }
.band-row { display: flex; align-items: center; gap: 6px; font-size: 12px; margin-top: 3px; }
.band-swatch { width: 18px; height: 10px; border-radius: 2px; flex: none; }
.band-swatch.hollow { border: 1px dashed var(--el-border-color); background: transparent !important; }
.metric-block { margin: 2px 0 10px; }
.metric-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.metric-cap { font-size: 12px; color: var(--el-text-color-secondary); }
.metric-step { display: flex; align-items: center; }
.metric-step-label { font-size: 12px; color: var(--el-text-color-secondary); flex: none; }
.compare-grid { display: flex; flex-direction: column; gap: 2px; }
.cmp-row { display: grid; grid-template-columns: 44px 1fr 1fr 1fr; gap: 2px; font-size: 12px; }
.cmp-row > span { background: var(--el-fill-color-light); padding: 5px 6px; border-radius: 3px; }
.cmp-row.head > span { background: transparent; color: var(--el-text-color-secondary); font-weight: 600; }
.neg { color: var(--el-color-danger); }
.muted { color: var(--el-text-color-secondary); }
.history-item { padding: 8px 10px; border: 1px solid var(--el-border-color-lighter); border-radius: 6px; margin-bottom: 6px; cursor: pointer; position: relative; }
.history-item.active { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.history-label { font-size: 13px; font-weight: 600; padding-right: 120px; }
.history-meta { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; }
.history-actions { position: absolute; right: 8px; top: 8px; }
</style>
