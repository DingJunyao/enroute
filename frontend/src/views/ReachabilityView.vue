<script setup lang="ts">
/** 可达性分析：等时间线/等距离线/等成本线 + 点位反查。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, RefreshRight } from '@element-plus/icons-vue'
import MapContainer from '../components/MapContainer.vue'
import { usePlacesStore } from '../stores/places'
import { useConfigStore } from '../stores/config'
import {
  deleteAnalysis,
  getAnalysis,
  listAnalyses,
  pollJob,
  queryAnalysisPoint,
  recomputeAnalysis,
  recontourAnalysis,
  startAnalysis,
} from '../api'
import type { AnalysisFull, AnalysisSummary, Policy, QueryPointResult } from '../types'
import { POLICY_LABELS } from '../utils/format'
import type { OverlaySpec } from '../map'
import { cancelPick, requestPick } from '../map/pickManager'

const places = usePlacesStore()
const config = useConfigStore()
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const originId = ref<number | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const policy = ref<Policy>('time')
/** 采样：最大半径 + 分度（km），实际圈数由两者计算 */
const radiusMax = ref(14)
const radiusStep = ref(4)
/** 显示指标：单选，记住上次选择 */
const DISPLAY_METRIC_KEY = 'enroute.reachability.displayMetric'
const savedMetric = localStorage.getItem(DISPLAY_METRIC_KEY)
const displayMetric = ref<MetricKey>(
  savedMetric === 'time' || savedMetric === 'distance' || savedMetric === 'cost' ? savedMetric : 'time',
)
/** 重点地点：逐个精确取值（每点 1 次请求），并让周边等值线局部更准 */
const focusPoints = ref<Array<{ name: string; lng: number; lat: number }>>([])
const focusPlaceId = ref<number | null>(null)
const focusPicking = ref(false)
/** 等值线阈值：每个指标只填最大档 + 分度，档位自动展开 */
const levelCfg = reactive({
  time: { max: 60, step: 15 },
  distance: { max: 50, step: 10 },
  cost: { max: 50, step: 10 },
})

const running = ref(false)
const progress = ref(0)
const current = ref<AnalysisFull | null>(null)
const history = ref<AnalysisSummary[]>([])
const queryTip = ref<QueryPointResult | null>(null)
const hoverTip = ref<{ x: number; y: number; flip: boolean; items: Array<{ text: string; color: string }> } | null>(null)

const origin = computed(() => places.items.find((p) => p.id === originId.value) || null)
const canRun = computed(() => !!(origin.value && origin.value.lng != null))

const METRIC_META = {
  time: { label: '等时间线', unit: '分钟', group: 'contour-time', palette: ['#67c23a', '#3fb27f', '#409eff', '#b37ae0', '#e6a23c', '#f56c6c'] },
  distance: { label: '等距离线', unit: 'km', group: 'contour-distance', palette: ['#9a6dd7', '#7b5cc7', '#5a8fd9', '#4aa8c9', '#3fc9a9', '#59d97c'] },
  cost: { label: '等成本线', unit: '元', group: 'contour-cost', palette: ['#f56c6c', '#f0794a', '#e6a23c', '#d9b13b', '#b3c23b', '#8fc23b'] },
} as const
type MetricKey = keyof typeof METRIC_META
const METRIC_KEYS: MetricKey[] = ['time', 'distance', 'cost']

/** 最大档上限（按显示单位） */
const LEVEL_MAX_LIMIT: Record<MetricKey, number> = { time: 240, distance: 200, cost: 500 }

/** 由「最大 + 分度」展开档位：分度, 2×分度, …, 最大值 */
function buildSteps(max: number, step: number): number[] {
  const m = Math.max(1, Math.round(max))
  const s = Math.max(1, Math.round(step))
  if (s >= m) return [m]
  const out: number[] = []
  for (let v = s; v < m; v += s) out.push(v)
  out.push(m)
  return out
}

/** 首圈过大时（如 10km），圈内插值误差会被放大（跨江/跨河尤其明显），
 *  自动在首圈内插入 1/4、1/2、3/4 三个加密圈 */
const radiiList = computed(() => {
  const base = buildSteps(radiusMax.value, radiusStep.value)
  const first = base[0]
  if (first < 6) return base
  const inner = [first * 0.25, first * 0.5, first * 0.75]
    .map((r) => Math.round(r * 10) / 10)
    .filter((r) => r >= 0.5)
  return [...new Set([...inner, ...base])].sort((a, b) => a - b)
})
const innerRingCount = computed(() => radiiList.value.length - buildSteps(radiusMax.value, radiusStep.value).length)
const sampleCount = computed(() => radiiList.value.length * 16)

// ---- 重点地点：从已存地点添加 / 地图点选，运行分析后逐点精确取值 ----
function addFocusPlace(id: number | null) {
  focusPlaceId.value = null
  if (id == null) return
  const p = places.items.find((x) => x.id === id)
  if (!p || p.lng == null || p.lat == null) {
    ElMessage.warning('该地点尚未设置坐标')
    return
  }
  if (focusPoints.value.some((f) => Math.abs(f.lng - p.lng!) < 1e-7 && Math.abs(f.lat - p.lat!) < 1e-7)) return
  focusPoints.value.push({ name: p.name, lng: p.lng, lat: p.lat })
}

function toggleFocusPick() {
  if (focusPicking.value) {
    cancelPick()
    focusPicking.value = false
    return
  }
  focusPicking.value = true
  requestPick((lng, lat) => {
    focusPicking.value = false
    focusPoints.value.push({ name: `${lng.toFixed(4)}, ${lat.toFixed(4)}`, lng, lat })
  })
}

function removeFocus(i: number) {
  focusPoints.value.splice(i, 1)
}

const focusMarkers = computed<OverlaySpec[]>(() =>
  focusPoints.value.map((f, i) => ({
    kind: 'marker',
    group: 'focus',
    id: `focus-${i}`,
    pos: { lng: f.lng, lat: f.lat },
    opts: { label: f.name, color: '#f56c6c' },
  })),
)
watch(focusMarkers, (specs) => mapRef.value?.setOverlays('focus', specs), { deep: true })

function levelSteps(metric: MetricKey) {
  return buildSteps(levelCfg[metric].max, levelCfg[metric].step)
}

/** 档位换算成后端单位（时间秒 / 距离米 / 成本元） */
function levelValues(metric: MetricKey): number[] {
  const steps = levelSteps(metric)
  if (metric === 'time') return steps.map((v) => v * 60)
  if (metric === 'distance') return steps.map((v) => v * 1000)
  return steps
}

const METRIC_UNIT_SCALE: Record<MetricKey, number> = { time: 60, distance: 1000, cost: 1 }

/** 历史分析参数回填：从原始列表反推「最大 + 分度」。
 *  列表里可能含内圈加密点，用「间隔中位数」还原真实分度，避免把 1/4 加密步长误当成用户分度 */
function syncRadiusForm(radii: number[]) {
  const arr = [...new Set(radii.filter((v) => v > 0))].sort((a, b) => a - b)
  if (!arr.length) return
  radiusMax.value = Math.round(arr[arr.length - 1])
  const gaps = arr
    .slice(1)
    .map((v, i) => v - arr[i])
    .filter((g) => g > 0)
    .sort((a, b) => a - b)
  const median = gaps.length ? gaps[Math.floor(gaps.length / 2)] : arr[0]
  radiusStep.value = Math.max(1, Math.round(median))
}

function syncLevelForm(metric: MetricKey, levels: number[]) {
  const arr = [...new Set(levels.filter((v) => v > 0))].sort((a, b) => a - b)
  if (!arr.length) return
  const scale = METRIC_UNIT_SCALE[metric]
  const disp = arr.map((v) => Math.round(v / scale))
  levelCfg[metric].max = Math.max(1, disp[disp.length - 1])
  const gaps = disp.slice(1).map((v, i) => v - disp[i]).filter((g) => g > 0)
  levelCfg[metric].step = Math.max(1, Math.round(gaps.length ? Math.min(...gaps) : disp[0]))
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
watch(radiusMax, (mx) => {
  if (radiusStep.value > mx) radiusStep.value = Math.max(1, Math.round(mx))
})

onMounted(async () => {
  await Promise.all([places.fetch(), config.fetch(), refreshHistory()])
  if (!originId.value) {
    const home = places.items.find((p) => p.name.includes('家') && p.lng != null)
    originId.value = home?.id ?? places.located[0]?.id ?? null
  }
  mapRef.value?.onClick((pos) => onMapClick(pos.lng, pos.lat))
  mapRef.value?.onMouseMove(onHover)
  mapRef.value?.onMouseOut(() => (hoverTip.value = null))
})

async function refreshHistory() {
  history.value = await listAnalyses()
}

watch(originId, () => {
  current.value = null
  hoverTip.value = null
  clearContours()
})

function clearContours() {
  for (const m of Object.keys(METRIC_META)) mapRef.value?.clearGroup(METRIC_META[m as keyof typeof METRIC_META].group)
  queryTip.value = null
}

async function runAnalysis(force = false) {
  const o = origin.value
  if (!o || o.lng == null) {
    ElMessage.warning('请先选择有坐标的起点')
    return
  }
  const radii = radiiList.value
  if (radii.length < 2) {
    ElMessage.warning('至少需要两圈采样：请把半径分度调小于最大半径')
    return
  }
  if (sampleCount.value > 1200) {
    ElMessage.warning(`采样点过多（${sampleCount.value} 次请求），请增大半径分度或减小最大半径`)
    return
  }

  running.value = true
  progress.value = 0
  try {
    const started = await startAnalysis({
      origin: { name: o.name, lng: o.lng, lat: o.lat! },
      origin_place_id: o.id,
      policy: policy.value,
      depart_at: departMode.value === 'custom' && departAt.value ? departAt.value : null,
      radii_km: radii,
      time_levels: levelValues('time'),
      distance_levels: levelValues('distance'),
      cost_levels: levelValues('cost'),
      focus_points: focusPoints.value.map((f) => ({ name: f.name, lng: f.lng, lat: f.lat })),
      force,
    })
    let analysisId: number
    if (started.cached && started.analysis_id) {
      analysisId = started.analysis_id
    } else if (started.job_id) {
      const result = await pollJob<{ analysis_id: number }>(started.job_id, (p) => (progress.value = p))
      analysisId = result.analysis_id
    } else {
      throw new Error('未返回任务')
    }
    await loadAnalysis(analysisId)
    await refreshHistory()
  } catch (err: any) {
    ElMessage.error(err.message || '分析失败')
  } finally {
    running.value = false
  }
}

async function loadAnalysis(id: number) {
  current.value = await getAnalysis(id)
  hoverTip.value = null
  // 同步表单参数与该分析一致
  const p = current.value.params
  policy.value = p.policy || 'time'
  syncRadiusForm(p.radii_km || [])
  if (p.depart_at) {
    departMode.value = 'custom'
    departAt.value = p.depart_at
  } else {
    departMode.value = 'now'
  }
  METRIC_KEYS.forEach((m) => syncLevelForm(m, p.levels?.[m] || []))
  focusPoints.value = (p.focus_points || []).map((f: any) => ({
    name: f.name || '重点地点',
    lng: f.lng,
    lat: f.lat,
  }))
  renderContours()
  mapRef.value?.setCenter({ lng: current.value.origin_lng, lat: current.value.origin_lat }, 12)
}

async function applyLevels() {
  if (!current.value) return
  const metric = displayMetric.value
  try {
    const patch: Partial<Record<MetricKey, number[]>> = { [metric]: levelValues(metric) }
    current.value = await recontourAnalysis(current.value.id, patch)
    renderContours()
    ElMessage.success(`等值线已按新阈值重绘（${METRIC_META[metric].label}，零 API 成本）`)
  } catch (err: any) {
    ElMessage.error(err.message)
  }
}

async function recompute(id: number) {
  running.value = true
  progress.value = 0
  try {
    const { job_id } = await recomputeAnalysis(id)
    await pollJob(job_id, (p) => (progress.value = p))
    await loadAnalysis(id)
    await refreshHistory()
    ElMessage.success('重算完成')
  } catch (err: any) {
    ElMessage.error(err.message || '重算失败')
  } finally {
    running.value = false
  }
}

async function removeAnalysis(id: number) {
  await ElMessageBox.confirm('删除该历史分析？', '确认', { type: 'warning' })
  await deleteAnalysis(id)
  if (current.value?.id === id) {
    current.value = null
    clearContours()
  }
  await refreshHistory()
}

/** 十六进制颜色 → RGB */
function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '')
  const n = parseInt(h.length === 3 ? h.split('').map((c) => c + c).join('') : h, 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function rgbToHex(r: number, g: number, b: number): string {
  return `#${[r, g, b].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('')}`
}

/** 在调色板锚点间按比例插值：层级再多也不会坍缩成同一个颜色 */
function rampColor(metric: keyof typeof METRIC_META, t: number): string {
  const palette = METRIC_META[metric].palette
  const x = Math.min(1, Math.max(0, t)) * (palette.length - 1)
  const i = Math.min(palette.length - 2, Math.floor(x))
  const f = x - i
  const a = hexToRgb(palette[i])
  const b = hexToRgb(palette[i + 1])
  return rgbToHex(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)
}

/** 射线法：判断点是否在环内（用于计算色带挖空） */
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

/** 环的面积（shoelace，仅用于挑选代表环） */
function ringArea(ring: Array<[number, number]>): number {
  let s = 0
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    s += ring[j][0] * ring[i][1] - ring[i][0] * ring[j][1]
  }
  return Math.abs(s / 2)
}

/** 各指标标注的放射方向：分开摆放，避免多指标同时显示时标签互相压字 */
const LABEL_BEARING: Record<MetricKey, number> = { time: 135, distance: 45, cost: 315 }

/** 取环上靠近指定方位角的顶点放标注：同心环的标注沿该方向排开 */
function pickLabelPoint(ring: Array<[number, number]>, olng: number, olat: number, target: number): [number, number] {
  let best = ring[0]
  let bestScore = Infinity
  const cosLat = Math.cos((olat * Math.PI) / 180)
  for (const p of ring) {
    const dx = (p[0] - olng) * cosLat
    const dy = p[1] - olat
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

/** 球面距离（米）与方位角（度，正北为 0） */
function geoFromOrigin(o: { lng: number; lat: number }, lng: number, lat: number) {
  const R = 6371000
  const p1 = (o.lat * Math.PI) / 180
  const p2 = (lat * Math.PI) / 180
  const dp = p2 - p1
  const dl = ((lng - o.lng) * Math.PI) / 180
  const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2
  const d = 2 * R * Math.asin(Math.min(1, Math.sqrt(a)))
  const y = Math.sin(dl) * Math.cos(p2)
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl)
  const bearing = ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360
  return { d, bearing }
}

/** 从已存极坐标网格插值出当前坐标的 时间/距离/成本（不请求后端） */
function sampleAt(lng: number, lat: number): { time: number; distance: number; cost: number } | null {
  const r = current.value?.result
  if (!r?.grids || !r.grid_meta) return null
  const radii = r.grid_meta.radii_km
  const rows = radii.length
  const cols = r.grid_meta.angles_deg.length
  const rMax = radii[rows - 1]
  if (!(rMax > 0) || rows < 2 || cols < 3) return null
  const { d, bearing } = geoFromOrigin(r.origin, lng, lat)
  if (d > rMax * 1000 * 1.02) return null
  const fr = Math.min(rows - 1, Math.max(0, (d / (rMax * 1000)) * (rows - 1)))
  const j0 = Math.floor(fr)
  const j1 = Math.min(rows - 1, j0 + 1)
  const wr = fr - j0
  const fc = (bearing / 360) * cols
  const i0 = Math.floor(fc) % cols
  const i1 = (i0 + 1) % cols
  const wa = fc - Math.floor(fc)
  const interp = (grid: number[][]) =>
    grid[j0][i0] * (1 - wa) * (1 - wr) +
    grid[j0][i1] * wa * (1 - wr) +
    grid[j1][i0] * (1 - wa) * wr +
    grid[j1][i1] * wa * wr
  return {
    time: interp(r.grids.time_grid),
    distance: interp(r.grids.distance_grid),
    cost: interp(r.grids.cost_grid),
  }
}

function fmtMetric(metric: MetricKey, v: number): string {
  if (metric === 'time') {
    const mins = Math.round(v / 60)
    return mins < 60 ? `${mins} 分钟` : `${Math.floor(mins / 60)}:${String(mins % 60).padStart(2, '0')}`
  }
  if (metric === 'distance') return `${(v / 1000).toFixed(1)} km`
  return `¥${v.toFixed(1)}`
}

function fmtTimeMinutes(mins: number): string {
  return `${Math.floor(mins / 60)}:${String(mins % 60).padStart(2, '0')}`
}

/** 区间文本：同一区间内只用一种单位，避免「50 分钟–1:00」这种混排 */
function fmtBand(metric: MetricKey, lo: number, hi: number): string {
  if (metric === 'time') {
    const lm = Math.round(lo / 60)
    const hm = Math.round(hi / 60)
    return hm > 60 ? `${fmtTimeMinutes(lm)}–${fmtTimeMinutes(hm)}` : `${lm}–${hm} 分钟`
  }
  if (metric === 'distance') return `${(lo / 1000).toFixed(1)}–${(hi / 1000).toFixed(1)} km`
  return `¥${lo.toFixed(1)}–${hi.toFixed(1)}`
}

/** 地图上实际渲染的档位（来自结果参数，而非表单草稿） */
function displayedLevels(metric: MetricKey): number[] {
  const raw = current.value?.result.params.levels?.[metric] || []
  return [...new Set(raw.filter((v) => v > 0))].sort((a, b) => a - b)
}

/** 光标值落在哪一档区间，并取该色带的颜色 */
function describeBand(metric: MetricKey, value: number): { text: string; color: string } {
  const levels = displayedLevels(metric)
  const label = METRIC_META[metric].label
  const approx = fmtMetric(metric, value)
  if (!levels.length) return { text: `${label} ${approx}`, color: '#909399' }
  const n = levels.length
  let lo = 0
  let hi: number | null = null
  let idx = 0
  for (let k = 0; k < levels.length; k++) {
    if (value <= levels[k]) {
      hi = levels[k]
      idx = k
      break
    }
    lo = levels[k]
  }
  const color = rampColor(metric, n <= 1 ? 1 : idx / (n - 1))
  if (hi == null) return { text: `${label} > ${fmtMetric(metric, lo)}（约 ${approx}）`, color }
  if (lo === 0) return { text: `${label} ≤ ${fmtMetric(metric, hi)}（约 ${approx}）`, color }
  return { text: `${label} ${fmtBand(metric, lo, hi)}（约 ${approx}）`, color }
}

let lastHoverAt = 0
function onHover(pos: { lng: number; lat: number }, pixel: { x: number; y: number }) {
  if (!current.value) return
  const now = performance.now()
  if (now - lastHoverAt < 40) return
  lastHoverAt = now
  const s = sampleAt(pos.lng, pos.lat)
  const actives = [displayMetric.value]
  if (!s || actives.length === 0) {
    if (hoverTip.value) hoverTip.value = null
    return
  }
  hoverTip.value = {
    x: pixel.x,
    y: pixel.y,
    // 靠近右侧时翻转到光标左侧，避免气泡被地图边缘裁掉
    flip: (document.querySelector('.map-box')?.clientWidth ?? 0) - pixel.x < 260,
    items: actives.map((m) => describeBand(m, s[m])),
  }
}

const contourSpecs = computed(() => {
  if (!current.value) return []
  const result = current.value.result
  const origin = result.origin
  const specs: Array<{ metric: keyof typeof METRIC_META; specs: OverlaySpec[] }> = []
  for (const metric of Object.keys(METRIC_META) as Array<keyof typeof METRIC_META>) {
    if (metric !== displayMetric.value) continue
    const meta = METRIC_META[metric]
    const key = `${metric}_contours` as 'time_contours'
    const items = [...new Map((result.contours[key] || []).map((it) => [it.level, it])).values()].sort(
      (a, b) => a.level - b.level,
    )
    const n = items.length
    const list: OverlaySpec[] = []
    // 从外层往内画：每档只填「本档与内一档之间的色带」（内一档作为洞），
    // 避免同心多边形层层叠加导致颜色混杂、中心接近不透明
    for (let i = n - 1; i >= 0; i--) {
      const item = items[i]
      const color = rampColor(metric, n <= 1 ? 1 : i / (n - 1))
      const innerRings = i > 0 ? items[i - 1].rings : []
      item.rings.forEach((ring, ri) => {
        const holes = innerRings.filter((r) => r.length >= 4 && pointInRing(r[0], ring))
        list.push({
          kind: 'polygon',
          group: meta.group,
          id: `${metric}-${item.level}-${ri}`,
          points: ring.map(([lng, lat]) => ({ lng, lat })),
          holes: holes.map((h) => h.map(([lng, lat]) => ({ lng, lat }))),
          opts: {
            color,
            fillColor: color,
            fillOpacity: 0.3,
            weight: 1.5,
            opacity: 0.95,
          },
        })
      })
      // 数值标注：每档取面积最大的环，沿指标专属方向摆放；相邻档左右交错，减少压字
      const labelRing = [...item.rings].sort((a, b) => ringArea(b) - ringArea(a))[0]
      if (labelRing && labelRing.length >= 4) {
        const bearing = LABEL_BEARING[metric] + (i % 2 === 0 ? -14 : 14)
        const [lng, lat] = pickLabelPoint(labelRing, origin.lng, origin.lat, bearing)
        list.push({
          kind: 'label',
          group: meta.group,
          id: `${metric}-${item.level}-lbl`,
          pos: { lng, lat },
          opts: { text: levelLabel(metric, item.level), color },
        })
      }
    }
    specs.push({ metric, specs: list })
  }
  return specs
})

function renderContours() {
  for (const { metric, specs } of contourSpecs.value) {
    mapRef.value?.setOverlays(METRIC_META[metric].group, specs)
  }
  // 单选：清掉其他指标留下的图层
  for (const m of METRIC_KEYS) {
    if (m !== displayMetric.value) mapRef.value?.clearGroup(METRIC_META[m].group)
  }
  const o = current.value?.result?.origin
  if (o) {
    mapRef.value?.setOverlays('origin', [
      { kind: 'marker', group: 'origin', id: 'origin', pos: o, opts: { label: current.value?.origin_name || '起点', color: '#f56c6c' } },
    ])
  }
}

watch(displayMetric, (m) => {
  localStorage.setItem(DISPLAY_METRIC_KEY, m)
  hoverTip.value = null
  if (current.value) renderContours()
})

async function onMapClick(lng: number, lat: number) {
  if (!current.value || focusPicking.value) return
  try {
    queryTip.value = await queryAnalysisPoint(current.value.id, lng, lat)
  } catch (err: any) {
    ElMessage.warning(err.message)
  }
}

function levelLabel(metric: keyof typeof METRIC_META, level: number) {
  if (metric === 'time') return `${Math.round(level / 60)} 分钟`
  if (metric === 'distance') return `${(level / 1000).toFixed(level % 1000 ? 1 : 0)} km`
  return `¥${level}`
}

function legendItems(metric: keyof typeof METRIC_META) {
  const raw = current.value?.result.contours[`${metric}_contours` as 'time_contours'] || []
  const items = [...new Map(raw.map((it) => [it.level, it])).values()]
  const n = items.length
  return items.map((it, i) => ({ level: it.level, color: rampColor(metric, n <= 1 ? 1 : i / (n - 1)) }))
}
</script>

<template>
  <div class="view-shell">
    <div class="view-side">
      <div class="card">
        <h3 class="card-title">分析条件</h3>
        <div class="field-row">
          <span class="field-label">起点</span>
          <el-select v-model="originId" placeholder="选择起点（家/公司…）" style="flex: 1" size="small">
            <el-option v-for="p in places.items" :key="p.id" :value="p.id" :label="p.name" :disabled="p.lng == null" />
          </el-select>
        </div>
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
            format="YYYY-MM-DD HH:mm"
            value-format="YYYY-MM-DDTHH:mm:ss"
            placeholder="出发时间"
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
          <span class="field-label">最大半径</span>
          <el-input-number v-model="radiusMax" size="small" :min="2" :max="200" :step="1" controls-position="right" style="width: 104px" />
          <span class="hint-text">km</span>
          <span class="hint-text" :class="{ 'hint-warn': sampleCount > 400 }" style="margin-left: auto">
            {{ radiiList.length }} 圈 · {{ sampleCount }} 次
          </span>
        </div>
        <div class="field-row">
          <span class="field-label">半径分度</span>
          <el-slider
            v-model="radiusStep"
            :min="1"
            :max="Math.max(2, radiusMax)"
            size="small"
            :show-tooltip="false"
            style="flex: 1; margin-right: 8px"
          />
          <span class="hint-text">{{ radiusStep }} km</span>
        </div>
        <div v-if="innerRingCount" class="hint-text" style="margin: -4px 0 8px 88px">
          首圈内自动加密 {{ innerRingCount }} 圈，减小跨江/跨河地点的插值误差
        </div>
        <div class="field-row">
          <span class="field-label">重点地点</span>
          <el-select
            v-model="focusPlaceId"
            size="small"
            placeholder="从已存地点添加"
            filterable
            style="flex: 1"
            @change="addFocusPlace"
          >
            <el-option v-for="p in places.located" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
          <el-button size="small" :type="focusPicking ? 'primary' : 'default'" @click="toggleFocusPick">
            {{ focusPicking ? '点击地图…' : '地图点选' }}
          </el-button>
        </div>
        <div v-if="focusPoints.length" class="focus-tags">
          <el-tag
            v-for="(f, i) in focusPoints"
            :key="`${f.lng}-${f.lat}-${i}`"
            size="small"
            closable
            @close="removeFocus(i)"
          >
            {{ f.name }}
          </el-tag>
        </div>
        <div v-if="current?.result.focus_results?.length" class="focus-results">
          <div v-for="(f, i) in current.result.focus_results" :key="i" class="focus-result">
            <span class="focus-dot" :class="{ bad: !f.ok }"></span>
            <b>{{ f.name }}</b>
            <span v-if="f.ok" class="hint-text">
              {{ fmtMetric('time', f.duration_s!) }} · {{ fmtMetric('distance', f.distance_m!) }} ·
              {{ fmtMetric('cost', f.cost_yuan!) }}
            </span>
            <span v-else class="hint-warn">取值失败</span>
          </div>
        </div>
        <el-alert
          v-if="departMode === 'custom'"
          type="info"
          :closable="false"
          style="margin: 6px 0"
          show-icon
          :title="'API 无未来路况，指定时间按时段系数折算（设置页可调）'"
        />
        <el-button type="primary" style="width: 100%" :loading="running" :disabled="!canRun" @click="runAnalysis(false)">
          {{ current ? '按新条件分析' : '开始分析' }}
        </el-button>
        <div v-if="running" style="margin-top: 8px">
          <el-progress :percentage="Math.round(progress * 100)" :stroke-width="8" />
        </div>
        <div v-if="current" style="margin-top: 8px">
          <el-button size="small" style="width: 100%" :icon="RefreshRight" :loading="running" @click="recompute(current.id)">
            显式重算（绕过缓存，重新调 API）
          </el-button>
        </div>
      </div>

      <div class="card">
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
        <el-button size="small" style="width: 100%" :disabled="!current" @click="applyLevels">
          应用阈值（从已存网格重绘，零成本）
        </el-button>
      </div>

      <div class="card">
        <h3 class="card-title">历史分析（结果已持久化，秒开）</h3>
        <el-empty v-if="history.length === 0" description="暂无" :image-size="60" />
        <div v-for="h in history" :key="h.id" class="history-item" :class="{ active: current?.id === h.id }" @click="loadAnalysis(h.id)">
          <div class="history-label">{{ h.label }}</div>
          <div class="history-meta">
            {{ h.provider }} · {{ h.ok_rate != null ? `采样 ${Math.round(h.ok_rate * 100)}%` : '' }}
            {{ h.duration_ms ? `· ${(h.duration_ms / 1000).toFixed(1)}s` : '' }} · {{ h.computed_at?.slice(0, 16).replace('T', ' ') }}
          </div>
          <div class="history-actions">
            <el-button size="small" text type="primary" :icon="RefreshRight" @click.stop="recompute(h.id)">重算</el-button>
            <el-button size="small" text type="danger" :icon="Delete" @click.stop="removeAnalysis(h.id)" />
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef">
      <div v-if="!current" class="map-tip">选择起点后点击「开始分析」，等值线将显示在地图上</div>
      <div v-else-if="queryTip" class="map-tip">
        <b>{{ queryTip.note }}</b><br />
        🕐 到达约 {{ Math.round(queryTip.duration_s / 60) }} 分钟 · 📏 {{ (queryTip.distance_m / 1000).toFixed(1) }} km · 💰 {{ queryTip.cost_yuan }} 元
        <el-button size="small" text style="padding: 0; margin-left: 8px" @click="queryTip = null">关闭</el-button>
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
      <div v-if="current" class="legend">
        <template v-for="m in [displayMetric]" :key="m">
          <div class="legend-title">{{ METRIC_META[m].label }}</div>
          <div v-for="(it, i) in legendItems(m)" :key="`${m}-${i}`" class="legend-item">
            <span class="legend-swatch" :style="{ background: it.color }"></span>
            {{ levelLabel(m, it.level) }}
          </div>
        </template>
      </div>
    </MapContainer>
  </div>
</template>

<style scoped>
.metric-block { margin-bottom: 10px; }
.metric-radio { display: flex; margin-bottom: 10px; }
.metric-radio :deep(.el-radio-button) { flex: 1; }
.metric-radio :deep(.el-radio-button__inner) { width: 100%; padding: 6px 4px; }
.metric-head { display: flex; align-items: center; gap: 6px; }
.metric-head .el-checkbox { flex: 1; min-width: 0; }
.metric-cap { font-size: 12px; color: var(--el-text-color-secondary); }
.metric-step { display: flex; align-items: center; margin-top: 2px; }
.metric-step-label { font-size: 12px; color: var(--el-text-color-secondary); }
.hint-text { font-size: 12px; color: var(--el-text-color-secondary); white-space: nowrap; }
.hint-warn { color: var(--el-color-warning); font-weight: 600; }
.focus-tags { display: flex; flex-wrap: wrap; gap: 4px; margin: -2px 0 8px 88px; }
.focus-results { margin: 0 0 10px 88px; }
.focus-result { display: flex; align-items: center; gap: 6px; font-size: 12px; line-height: 1.8; }
.focus-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--el-color-success); flex-shrink: 0; }
.focus-dot.bad { background: var(--el-color-danger); }
.history-item { padding: 8px 10px; border: 1px solid var(--el-border-color-lighter); border-radius: 6px; margin-bottom: 6px; cursor: pointer; position: relative; }
.history-item.active { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.history-label { font-size: 13px; font-weight: 600; padding-right: 120px; }
.history-meta { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; }
.history-actions { position: absolute; right: 8px; top: 8px; }
.legend-title { font-weight: 600; margin: 6px 0 2px; }
.legend { max-height: 46vh; overflow-y: auto; }
</style>
