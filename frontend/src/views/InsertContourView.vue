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
  ContourMetricKey,
  InsertContourResult,
  InsertContourSample,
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
const picked = ref<InsertContourSample | null>(null)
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
  if (picked.value?.ok) {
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
function corridorOutline(): Array<{ lng: number; lat: number }> {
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
  const halfW = Math.max(1500, total * (corridorPct.value / 100))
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
  const pushSide = (dir: 1 | -1) => {
    for (let k = 0; k < stations.length; k++) {
      const p = destinationPoint(stations[k], brg[k] + dir * 90, halfW)
      loop.push({ lng: p[0], lat: p[1] })
    }
  }
  pushSide(-1)
  pushSide(1)
  loop.push(loop[0])
  return loop
}

const previewSpecs = computed<OverlaySpec[]>(() => {
  if (origin.value?.lng == null || dest.value?.lng == null) return []
  // 已展示结果且宽度未改动时，色带本身就勾出了走廊，不再重复画预览
  if (result.value && Math.abs(corridorPct.value / 100 - result.value.params.corridor_ratio) < 0.005) return []
  const loop = corridorOutline()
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

function ringArea(ring: Array<[number, number]>): number {
  let s = 0
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    s += (ring[j][0] + ring[i][0]) * (ring[j][1] - ring[i][1])
  }
  return Math.abs(s / 2)
}

/** 同档等值线的嵌套分组：值场局部凹陷时同档会出现内环，需作为洞挖空 */
function groupBandRings(rings: [number, number][][]): Array<{ outer: [number, number][]; holes: [number, number][][] }> {
  const list = rings
    .filter((r) => r.length >= 4)
    .map((r) => ({ r, area: ringArea(r) }))
    .sort((a, b) => b.area - a.area)
  const n = list.length
  const parent: number[] = new Array(n).fill(-1)
  for (let i = 0; i < n; i++) {
    let best = -1
    let bestArea = Infinity
    for (let j = 0; j < n; j++) {
      if (j !== i && list[j].area > list[i].area && list[j].area < bestArea && pointInRing(list[i].r[0], list[j].r)) {
        best = j
        bestArea = list[j].area
      }
    }
    parent[i] = best
  }
  const depth = (i: number): number => (parent[i] === -1 ? 0 : depth(parent[i]) + 1)
  const groups: Array<{ outer: [number, number][]; holes: [number, number][][] }> = []
  const groupIdx: number[] = new Array(n).fill(-1)
  for (let i = 0; i < n; i++) {
    if (depth(i) % 2 === 0) {
      groupIdx[i] = groups.length
      groups.push({ outer: list[i].r, holes: [] })
    }
  }
  for (let i = 0; i < n; i++) {
    if (depth(i) % 2 === 1 && groupIdx[parent[i]] >= 0) {
      groups[groupIdx[parent[i]]].holes.push(list[i].r)
    }
  }
  return groups
}

/** 色带颜色：与可达性一致，按档位序号在色带标尺上取色 */
function bandColor(metric: ContourMetricKey, i: number, n: number): string {
  return rampColor(metric, n <= 1 ? 1 : i / (n - 1))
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
 * 分层设色等高线：从低档到高档**升序**逐层填色。
 * 走廊的值沿路线向外增大，与可达性（值从中心向外增大）方向一致，
 * 但低档环的内部几乎包住整个走廊 —— 若像可达性那样降序画，
 * 最后画的低档环会把高档色带全部盖掉（整片变绿）。升序画时
 * 本档环填「本档及以上」区域、同档内环作洞，高档随后覆盖其内部，
 * 最终可见的正是「相邻两档之间」的色带；谷区（近乎顺路）不着色。
 */
function bandSpecs(): OverlaySpec[] {
  if (!result.value) return []
  const metric = displayMetric.value
  const items = [...(result.value.contours[`${metric}_contours`] ?? [])].sort((a, b) => a.level - b.level)
  if (!items.length) return []
  const cx = (result.value.origin.lng + result.value.dest.lng) / 2
  const cy = (result.value.origin.lat + result.value.dest.lat) / 2
  const n = items.length
  const specs: OverlaySpec[] = []
  items.forEach((item, i) => {
    const color = bandColor(metric, i, n)
    groupBandRings(item.rings).forEach((g, gi) => {
      specs.push({
        kind: 'polygon',
        group: 'surface',
        id: `band-${metric}-${item.level}-${gi}`,
        points: g.outer.map(([lng, lat]) => ({ lng, lat })),
        holes: g.holes.map((h) => h.map(([lng, lat]) => ({ lng, lat }))),
        opts: { color, fillColor: color, fillOpacity: 0.16, weight: 1.2, opacity: 0.55 },
      })
    })
    // 数值标注：取面积最大的环，沿指标专属方向摆放，相邻档左右交错
    const labelRing = [...item.rings].sort((a, b) => ringArea(b) - ringArea(a))[0]
    if (labelRing && labelRing.length >= 4) {
      const bearing = LABEL_BEARING[metric] + (i % 2 === 0 ? -14 : 14)
      const [lng, lat] = pickLabelPoint(labelRing, cx, cy, bearing)
      specs.push({
        kind: 'label',
        group: 'surface',
        id: `iso-lbl-${metric}-${item.level}`,
        pos: { lng, lat },
        opts: { text: fmtLevel(metric, item.level), color },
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

// ---- 地图交互：悬停读数 / 点选候选 ----
function nearestSample(lng: number, lat: number): InsertContourSample | null {
  if (!result.value) return null
  const cos = Math.cos((lat * Math.PI) / 180)
  let best: InsertContourSample | null = null
  let bestD = Infinity
  for (const s of result.value.samples) {
    if (!s.ok) continue
    const dx = (s.lng - lng) * cos
    const dy = s.lat - lat
    const d = dx * dx + dy * dy
    if (d < bestD) {
      bestD = d
      best = s
    }
  }
  return best
}

/** 光标值落在哪一档区间，并取该色带的颜色（与可达性同款读法） */
function describeBand(metric: ContourMetricKey, value: number): { text: string; color: string } {
  const levels = displayedLevels(metric)
  const label = METRIC_META[metric].label
  const approx = fmtDelta(metric, value)
  if (!levels.length) return { text: `${label} ${approx}`, color: '#909399' }
  const n = levels.length
  let lo = 0
  let hi: number | null = null
  let idx = 0
  for (let k = 0; k < n; k++) {
    if (value <= levels[k]) {
      hi = levels[k]
      idx = k
      break
    }
    lo = levels[k]
  }
  const color = bandColor(metric, idx, n)
  if (hi == null) return { text: `${label} > ${fmtLevel(metric, lo)}（约 ${approx}）`, color }
  if (lo === 0) return { text: `${label} ≤ ${fmtLevel(metric, hi)}（近乎顺路，约 ${approx}）`, color }
  return { text: `${label} ${fmtLevel(metric, lo)} ~ ${fmtLevel(metric, hi)}（约 ${approx}）`, color }
}

function sampleValue(s: InsertContourSample, metric: ContourMetricKey): number {
  if (metric === 'distance') return s.delta_distance_m!
  if (metric === 'time') return s.delta_duration_s!
  return s.delta_cost_yuan!
}

function onHover(pos: { lng: number; lat: number }, pixel: { x: number; y: number }) {
  if (!result.value) return
  const s = nearestSample(pos.lng, pos.lat)
  if (!s) {
    hoverTip.value = null
    return
  }
  hoverTip.value = {
    x: pixel.x,
    y: pixel.y,
    flip: (document.querySelector('.map-box')?.clientWidth ?? 0) - pixel.x < 280,
    items: [describeBand(displayMetric.value, sampleValue(s, displayMetric.value))],
  }
}

function onMapClick(lng: number, lat: number) {
  if (!result.value) return
  const s = nearestSample(lng, lat)
  if (!s) return
  picked.value = s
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
    { color: 'transparent', label: `< ${fmt(levels[0])}（近乎顺路）` },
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
          色带越暖、层数越深表示插入代价越高；不着色的谷区近乎顺路。蓝色实线为直达路线。
        </div>
      </div>

      <div v-if="picked" class="card">
        <div style="display: flex; justify-content: space-between; align-items: center">
          <h3 class="card-title" style="margin: 0">选中插入点</h3>
          <el-button size="small" text :icon="Delete" @click="clearPick">清除</el-button>
        </div>
        <div class="hint-text" style="margin-bottom: 6px">{{ picked.lng.toFixed(5) }}, {{ picked.lat.toFixed(5) }}</div>
        <div class="compare-grid">
          <div class="cmp-row head">
            <span></span><span>直达</span><span>插入后</span><span>变化</span>
          </div>
          <div class="cmp-row">
            <span>路程</span>
            <span>{{ fmtDistance(result!.baseline.distance_m) }}</span>
            <span>{{ fmtDistance(picked.inserted_distance_m!) }}</span>
            <span class="neg">{{ fmtSigned(picked.delta_distance_m! / 1000, 1) }} km</span>
          </div>
          <div class="cmp-row">
            <span>耗时</span>
            <span>{{ fmtDuration(result!.baseline.duration_s) }}</span>
            <span>{{ fmtDuration(picked.inserted_duration_s!) }}</span>
            <span class="neg">{{ fmtSigned(picked.delta_duration_s! / 60, 0) }} 分</span>
          </div>
          <div class="cmp-row">
            <span>成本</span>
            <span>{{ fmtMoney(result!.baseline.cost_yuan) }}</span>
            <span>{{ fmtMoney(picked.inserted_cost_yuan!) }}</span>
            <span class="neg">{{ fmtSigned(picked.delta_cost_yuan!, 1) }} 元</span>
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
        <span class="muted"> · 悬停读数，点击选定候选插入点</span>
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
