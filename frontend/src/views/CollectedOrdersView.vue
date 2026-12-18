<script setup lang="ts">
/** 订单地图（实验）：把 order_watch 抓到的顺风车订单画在地图上，看线路分布。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { blockCollectedOrder, collectedTaskStatus, fetchCollectedAuditBlob, fetchCollectedOrders, fetchCollectedReportBlob, overrideCollectedOrder, runCollectedTask, searchPlaces, stopCollectedTask } from '../api'
import type { CollectedData, CollectedOrder } from '../types'
import MapContainer from '../components/MapContainer.vue'
import { usePlacesStore } from '../stores/places'
import type { OverlaySpec } from '../map'

const data = ref<CollectedData | null>(null)
const loading = ref(false)
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)
const selectedId = ref<number | null>(null)

// ---- 网页端运行 order-watch（采集/监控/地理编码/报告）----
const TOOL_APPS = ['hellobike', 'dida', 'didi', 'amap']
// 语义来源：哈啰的市内叫 tongcheng、其余平台叫 shinei，命令行会按平台自动映射/跳过
const TOOL_MODES = [
  { value: 'trip', label: '临时路线' },
  { value: 'tongcheng', label: '同城' },
  { value: 'kuacheng', label: '跨城' },
  { value: 'route', label: '常用路线' },
]
const tool = ref({
  action: 'harvest',
  apps: ['hellobike'] as string[],
  modes: ['trip', 'tongcheng', 'kuacheng', 'route'] as string[],
  minMatchHarvest: 80,
  noDetails: false,
  sources: ['trip'] as string[],
  interval: 0,
  sweeps: 10,
  minMatchMonitor: 0,
  phoneInterval: 5,
  notifyCapture: true,
})
const runState = ref<{ running: boolean; action: string | null; lines: string[]; exit: number | null }>({
  running: false, action: null, lines: [], exit: null,
})
let pollTimer: number | null = null
let renderTimer: number | null = null

async function pollStatus() {
  try {
    const st = await collectedTaskStatus()
    const wasRunning = runState.value.running
    runState.value = st
    if (wasRunning && !st.running) {
      // 任务刚结束
      if (st.action === 'geocode') {
        ElMessage.success('地理编码完成，刷新地图数据')
        await loadData()
      } else if (st.action === 'report') {
        ElMessage.success('统计报告已生成')
      }
      if (st.exit === 3) ElMessage.error('手机连接中断：请重新插好 USB 线、解锁手机后重新运行')
      else if (st.exit === 4) ElMessage.error('手机长时间未解锁，任务已结束：请点亮屏幕解锁后重新运行')
      else if (st.exit !== 0) ElMessage.warning(`任务退出码 ${st.exit}，见日志`)
    }
  } catch {
    /* 轮询失败忽略 */
  }
}

async function startRun() {
  const a = tool.value.action
  let params: Record<string, unknown> = {}
  if (a === 'harvest') {
    if (!tool.value.apps.length) return ElMessage.warning('请至少勾选一个平台')
    if (!tool.value.modes.length) return ElMessage.warning('请至少勾选一种行程类型')
    params = { apps: tool.value.apps, modes: tool.value.modes, minMatch: tool.value.minMatchHarvest, noDetails: tool.value.noDetails, notifyCapture: tool.value.notifyCapture }
  } else if (a === 'monitor') {
    if (!tool.value.apps.length) return ElMessage.warning('请至少勾选一个平台')
    if (!tool.value.sources.length) return ElMessage.warning('请至少勾选一种行程类型')
    params = { apps: tool.value.apps, sources: tool.value.sources, interval: tool.value.interval, sweeps: tool.value.sweeps, minMatch: tool.value.minMatchMonitor, notifyCapture: tool.value.notifyCapture }
  } else if (a === 'watch') {
    params = { phoneInterval: tool.value.phoneInterval }
  }
  try {
    await runCollectedTask(a, params)
    ElMessage.success('任务已启动')
    runState.value = { ...runState.value, running: true, action: a, lines: [] }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '启动失败')
  }
}

async function stopRun() {
  await stopCollectedTask()
  ElMessage.info('已发送中断信号')
}

const reportVisible = ref(false)
const reportBlobUrl = ref('')
async function openReport() {
  try {
    const blob = await fetchCollectedReportBlob()
    if (reportBlobUrl.value) URL.revokeObjectURL(reportBlobUrl.value)
    reportBlobUrl.value = URL.createObjectURL(blob)
    reportVisible.value = true
  } catch (e: any) {
    ElMessage.error(e?.response?.status === 404 ? '还没有统计报告：先运行一次「生成统计报告」' : '报告加载失败')
  }
}

const auditVisible = ref(false)
const auditBlobUrl = ref('')
async function openAudit() {
  try {
    const blob = await fetchCollectedAuditBlob()
    if (auditBlobUrl.value) URL.revokeObjectURL(auditBlobUrl.value)
    auditBlobUrl.value = URL.createObjectURL(blob)
    auditVisible.value = true
  } catch (e: any) {
    ElMessage.error(e?.response?.status === 404 ? '还没有核对页：先运行一次「生成核对页」' : '核对页加载失败')
  }
}

onMounted(() => {
  pollTimer = window.setInterval(pollStatus, 2000)
})
onBeforeUnmount(() => {
  if (pollTimer) window.clearInterval(pollTimer)
})

const PLATFORM_COLOR: Record<string, string> = {
  hellobike: '#1989fa',
  dida: '#ee3f3f',
  didi: '#ff8a00',
  amap: '#22ac38',
}
const PLATFORM_NAME: Record<string, string> = { hellobike: '哈啰', dida: '嘀嗒', didi: '滴滴', amap: '高德' }
/** 来源 → 展示分组（各平台叫法不同：哈啰「同城」≈ 嘀嗒/滴滴/高德「市内」） */
const SOURCE_GROUP: Record<string, string> = {
  tongcheng: '同城', shinei: '同城',
  kuacheng: '跨城',
  route: '常用路线',
  trip: '临时路线',
}
const SOURCE_GROUPS = ['同城', '跨城', '常用路线', '临时路线']
const MILEAGE_MAX = 600  // 里程滑块上限（库内最长 598km）
const SOURCE_NAME: Record<string, string> = {
  tongcheng: '同城', kuacheng: '跨城', trip: '行程', shinei: '市内', route: '常用路线',
}

const platformsPresent = computed(() =>
  Array.from(new Set((data.value?.orders ?? []).map((o) => o.platform))),
)
const filters = ref({
  platforms: [] as string[],          // 空 = 全部
  minMatch: 0,                        // 顺路度门槛，0 = 不过滤
  keyword: '',                        // 起终点文本过滤
  onlyRouted: false,
  day: '',                            // 出发日期，'' = 全部
  hour: 8,                            // 出发小时（时间轴）
  timeFilter: false,                  // 是否启用时间轴过滤
  blockHubs: true,                    // 屏蔽枢纽（火车站/客运站/机场）附近的单
  hubRadius: 500,
  showBlocked: false,              // 显示手动屏蔽的单
  sourceGroups: [] as string[],    // 来源分组筛选（空 = 全部）
  mileageRange: [0, 600] as [number, number],  // 里程区间 km（全区间 = 不过滤）
  refPlaceId: null as number | null,   // 上车点参照点（用户地点）
  refRadius: 3000,                     // 距参照点半径（米）
})

const days = computed(() =>
  Array.from(new Set((data.value?.orders ?? []).map((o) => o.depart_start.slice(0, 10)))).sort(),
)

function hourCount(day: string, hour: number): number {
  return (data.value?.orders ?? []).filter(
    (o) => (!day || o.depart_start.slice(0, 10) === day) && Number(o.depart_start.slice(11, 13)) === hour,
  ).length
}

const hourMarks = computed(() => {
  const m: Record<number, string> = {}
  for (const h of [0, 6, 12, 18, 23]) m[h] = `${h}时`
  return m
})

const placesStore = usePlacesStore()
const refPlace = computed(() =>
  placesStore.items.find((p) => p.id === filters.value.refPlaceId && p.lng != null && p.lat != null),
)
const placesWithCoords = computed(() => placesStore.items.filter((p) => p.lng != null && p.lat != null))

function observedMin(o: CollectedOrder): number | null {
  if (!o.first_seen || !o.last_seen) return null
  const a = new Date(o.first_seen.replace(' ', 'T')).getTime()
  const b = new Date(o.last_seen.replace(' ', 'T')).getTime()
  const m = Math.round((b - a) / 60000)
  return m > 0 ? m : null
}

async function setBlock(o: CollectedOrder, blocked: boolean) {
  await blockCollectedOrder(o.id, blocked)
  o.blocked = blocked
  ElMessage.success(blocked ? '已屏蔽该单' : '已取消屏蔽')
}

// ---- 重新定位 ----
const reloc = ref({
  visible: false, orderId: 0, side: 'pickup', q: '', city: '', loading: false,
  results: [] as { name: string; address?: string; lng?: number; lat?: number }[],
})
function openRelocate(o: CollectedOrder, side: 'pickup' | 'dropoff') {
  const raw = side === 'pickup' ? o.origin : o.dest
  reloc.value = {
    visible: true, orderId: o.id, side,
    q: cleanForSearch(raw), city: side === 'pickup' ? (o.origin_district || '') : (o.dest_district || ''),
    loading: false, results: [],
  }
}
function cleanForSearch(t: string): string {
  return (t || '')
    .replace(/距你\s*[\d.]+\s*km/ig, '')
    .replace(/(今天|明天|今晚|今早|明早|后天|大后天|\d{1,2}月\d{1,2}日)?\s*\d{1,2}[:：]\d{2}(\s*[-–—~至]\s*\d{1,2}[:：]\d{2})?\s*/, '')
    .replace(/[…。.]+$/, '')
    .replace(/^[•·●○]\s*/, '')
    .trim()
}
async function doSearch() {
  reloc.value.loading = true
  try {
    // 城市留空传「全国」：默认城市限定会在外市订单上搜出别的城市的同名点
    const r = await searchPlaces({ q: reloc.value.q, city: reloc.value.city.trim() || '全国' })
    reloc.value.results = r.results
    if (!r.results.length) ElMessage.info('没有候选，试试更短的关键词')
  } finally {
    reloc.value.loading = false
  }
}
async function applyReloc(p: { name: string; lng?: number; lat?: number }) {
  if (p.lng == null || p.lat == null) return
  await overrideCollectedOrder({ id: reloc.value.orderId, side: reloc.value.side, lng: p.lng, lat: p.lat, name: p.name })
  ElMessage.success('已重新定位')
  reloc.value.visible = false
  await loadData()
}

function distKm(a: { lng: number; lat: number }, b: { lng: number; lat: number }): number {
  const r = 6371
  const p1 = (a.lat * Math.PI) / 180, p2 = (b.lat * Math.PI) / 180
  const h = Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(((b.lng - a.lng) * Math.PI) / 360) ** 2
  return 2 * r * Math.asin(Math.sqrt(h))
}

/** 起或终点落在任一枢纽 hubRadius 米内 */
function nearHub(o: CollectedOrder, radiusM: number): boolean {
  const hubs = data.value?.hubs ?? []
  const r = radiusM / 1000
  for (const p of [o.pickup, o.dropoff]) {
    if (!p) continue
    for (const h of hubs) {
      if (distKm(p, h) <= r) return true
    }
  }
  return false
}

async function loadData() {
  loading.value = true
  try {
    data.value = await fetchCollectedOrders()
    if (!data.value.orders.length) {
      ElMessage.info('还没有可显示的订单数据')
      return
    }
    filters.value.platforms = [...platformsPresent.value]
    setTimeout(() => resetView(), 500)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '采集数据加载失败')
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  pollTimer = window.setInterval(pollStatus, 2000)
  await Promise.all([loadData(), placesStore.fetch()])
  if (data.value?.orders.length) {
    filters.value.platforms = [...platformsPresent.value]
    setTimeout(() => resetView(), 500)
  }
})

const blockedByHub = computed(() =>
  (data.value?.orders ?? []).filter(
    (o) =>
      !!(o.pickup && o.dropoff) &&
      filters.value.blockHubs &&
      nearHub(o, filters.value.hubRadius) &&
      !(filters.value.timeFilter && (o.depart_start.slice(0, 10) !== filters.value.day || Number(o.depart_start.slice(11, 13)) !== filters.value.hour)) &&
      !(filters.value.minMatch > 0 && (o.match_pct ?? 0) < filters.value.minMatch),
  ).length,
)

const filtered = computed(() => {
  const kw = filters.value.keyword.trim().toLowerCase()
  return (data.value?.orders ?? []).filter((o) => {
    if (filters.value.platforms.length && !filters.value.platforms.includes(o.platform)) return false
    const oSrc = o.sources?.[0] ?? ''
    if (filters.value.sourceGroups.length && !filters.value.sourceGroups.includes(SOURCE_GROUP[oSrc] || '其他')) return false
    if (filters.value.minMatch > 0 && (o.match_pct ?? 0) < filters.value.minMatch) return false
    if (filters.value.onlyRouted && !o.route) return false
    if (kw && !(`${o.origin}${o.dest}`.toLowerCase().includes(kw))) return false
    if (filters.value.timeFilter) {
      if (filters.value.day && o.depart_start.slice(0, 10) !== filters.value.day) return false
      if (Number(o.depart_start.slice(11, 13)) !== filters.value.hour) return false
    }
    if (!o.pickup || !o.dropoff) return false
    if (filters.value.blockHubs && nearHub(o, filters.value.hubRadius)) return false
    if (o.blocked && !filters.value.showBlocked) return false
    const [mmin, mmax] = filters.value.mileageRange
    const mileageActive = mmin > 0 || mmax < MILEAGE_MAX
    if (mileageActive) {
      if (mmin > 0 && (o.order_mileage_km ?? 0) < mmin) return false
      if (mmax < MILEAGE_MAX && (o.order_mileage_km ?? Infinity) > mmax) return false
    }
    if (refPlace.value && filters.value.refRadius > 0) {
      if (!o.pickup || distKm(o.pickup, { lng: refPlace.value.lng!, lat: refPlace.value.lat! }) * 1000 > filters.value.refRadius) return false
    }
    return true
  })
})

// 筛选变化 → 清除选中 + 地图同步重绘（防抖 250ms）
watch(filtered, () => {
  selectedId.value = null
  if (renderTimer) clearTimeout(renderTimer)
  renderTimer = window.setTimeout(() => { if (mapRef.value) render() }, 250)
})

function specsFor(highlightId: number | null): OverlaySpec[] {
  const specs: OverlaySpec[] = []
  for (const o of filtered.value) {
    const color = PLATFORM_COLOR[o.platform] ?? '#909399'
    const picked = highlightId === o.id
    const pts: [number, number][] | null = o.route ?? (o.pickup && o.dropoff ? [[o.pickup.lng, o.pickup.lat], [o.dropoff.lng, o.dropoff.lat]] : null)
    if (!pts || pts.length < 2) continue
    specs.push({
      kind: 'polyline', group: 'collected', id: `line-${o.id}`,
      points: pts.map(([lng, lat]) => ({ lng, lat })),
      opts: {
        color, weight: picked ? 6 : o.route ? 3 : 2,
        opacity: highlightId === null ? 0.75 : picked ? 1 : 0.3,
        dashArray: o.route ? null : '6 6',
      },
    })
    if (picked) {
      specs.push({ kind: 'marker', group: 'collected', id: `pk-${o.id}`, pos: { lng: o.pickup!.lng, lat: o.pickup!.lat }, opts: { label: '上车', color } })
      specs.push({ kind: 'marker', group: 'collected', id: `dp-${o.id}`, pos: { lng: o.dropoff!.lng, lat: o.dropoff!.lat }, opts: { label: '下车', color: '#f56c6c' } })
    }
  }
  return specs
}

function render() {
  mapRef.value?.setOverlays('collected', specsFor(selectedId.value))
}

function onSelect(o: CollectedOrder) {
  selectedId.value = selectedId.value === o.id ? null : o.id
  render()
  if (selectedId.value === o.id && o.pickup && o.dropoff) {
    mapRef.value?.fitPoints([{ lng: o.pickup.lng, lat: o.pickup.lat }, { lng: o.dropoff.lng, lat: o.dropoff.lat }])
  }
}

function resetView() {
  selectedId.value = null
  render()
  const pts = filtered.value.flatMap((o) => [o.pickup, o.dropoff].map((p) => ({ lng: p!.lng, lat: p!.lat })))
  mapRef.value?.fitPoints(pts)
}

function fmt(o: CollectedOrder): string {
  const p = o.price_yuan != null ? `${o.price_yuan}元` : '价格未知'
  const m = o.match_pct != null ? ` · ${o.match_pct}%顺路` : ''
  return `${p}${m}`
}
</script>

<template>
  <div class="collected-view">
    <aside class="panel">
      <div class="stats" v-if="data">
        <b>{{ data.geo_ok }}</b> / {{ data.total_in_db }} 单已定位 ·
        真实路线 <b>{{ data.routed }}</b> · 采集于 {{ data.generated_at?.slice(5, 16) }}
        <div class="hub-stats">枢纽 {{ (data.hubs ?? []).length }} 个 · 屏蔽中 <b>{{ blockedByHub }}</b> 单</div>
      </div>
      <div class="filters">
        <el-checkbox-group v-model="filters.sourceGroups" size="small">
          <el-checkbox-button v-for="g in SOURCE_GROUPS" :key="g" :value="g">{{ g }}</el-checkbox-button>
        </el-checkbox-group>
        <div class="tool-inline">
          <span class="lbl">里程</span>
          <el-slider v-model="filters.mileageRange" range :min="0" :max="MILEAGE_MAX" :step="10" size="small" :show-tooltip="false" style="flex: 1" />
          <span class="val">{{ filters.mileageRange[0] }}–{{ filters.mileageRange[1] }}km</span>
        </div>
        <div class="tool-inline">
          <span>上车点距</span>
          <el-select v-model="filters.refPlaceId" size="small" style="width: 110px" clearable placeholder="选参照点">
            <el-option v-for="p in placesWithCoords" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
          <el-slider
            v-model="filters.refRadius" :min="0" :max="5000" :step="250" size="small"
            :show-tooltip="false" style="flex: 1" :disabled="!filters.refPlaceId"
          />
          <span class="val">{{ filters.refPlaceId ? filters.refRadius + 'm' : '—' }}</span>
        </div>
        <el-checkbox-group v-model="filters.platforms" size="small">
          <el-checkbox-button
            v-for="p in platformsPresent" :key="p" :value="p"
            :style="{ color: PLATFORM_COLOR[p] }"
          >{{ PLATFORM_NAME[p] ?? p }}</el-checkbox-button>
        </el-checkbox-group>
        <div class="row">
          <span class="lbl">顺路度≥</span>
          <el-slider v-model="filters.minMatch" :min="0" :max="100" :step="5" size="small" :show-tooltip="false" style="flex: 1" />
          <span class="val">{{ filters.minMatch }}</span>
          <el-checkbox v-model="filters.onlyRouted" size="small">仅看真实路线</el-checkbox>
        </div>
        <div class="hub-row">
          <el-checkbox v-model="filters.blockHubs" size="small">屏蔽枢纽</el-checkbox>
          <el-checkbox v-model="filters.showBlocked" size="small">显示已屏蔽</el-checkbox>
          <el-slider
            v-model="filters.hubRadius" :min="0" :max="3000" :step="100" size="small"
            :show-tooltip="false" style="flex: 1" :disabled="!filters.blockHubs"
          />
          <span class="val">{{ filters.hubRadius }}m</span>
          <span class="hub-unit">m</span>
        </div>
        <div class="hub-note" v-if="filters.blockHubs">
          火车站/客运站/汽车站/机场 <b>{{ filters.hubRadius }}</b>m 内的单已隐藏（当前屏蔽 {{ blockedByHub }} 单）
        </div>
        <el-input v-model="filters.keyword" size="small" placeholder="过滤起终点关键词" clearable />
        <div class="time-axis">
          <div class="ta-head">
            <el-switch v-model="filters.timeFilter" size="small" />
            <span>时间轴</span>
            <span class="ta-count" v-if="filters.timeFilter">
              {{ filters.day || '全部日期' }} {{ filters.hour }}:00 前后 · 该时段 {{ hourCount(filters.day, filters.hour) }} 单
            </span>
          </div>
          <template v-if="filters.timeFilter">
            <el-select v-model="filters.day" size="small">
              <el-option label="全部日期" value="" />
              <el-option v-for="d in days" :key="d" :label="d" :value="d" />
            </el-select>
            <el-slider
              v-model="filters.hour" :min="0" :max="23" :step="1" size="small"
              :marks="hourMarks" :show-tooltip="false"
            />
          </template>
        </div>
      </div>
      <el-collapse class="tools">
        <el-collapse-item name="run" title="采集 / 监控 / 工具（本机执行）">
          <div class="tool-form">
            <el-select v-model="tool.action" size="small">
              <el-option label="采集订单（驱动手机翻列表）" value="harvest" />
              <el-option label="动态监控（连续观察）" value="monitor" />
              <el-option label="地理编码 + 路线" value="geocode" />
              <el-option label="生成统计报告" value="report" />
              <el-option label="生成核对页（截图+解析逐单核对）" value="audit" />
              <el-option label="后台监听推送（手机屏截图 + Mac 横幅，零接触）" value="watch" />
            </el-select>
            <template v-if="tool.action === 'watch'">
              <div class="tool-note">只读通道：轮询 Mac 横幅 + 手机纯截图（锁屏可用、不点击、不驱动手机）；新推送自动入库。与采集互斥——采集/监控勾选「同时读取通知」即附带同等监听。</div>
              <div class="tool-inline">
                <span>手机截图间隔</span>
                <el-input-number v-model="tool.phoneInterval" :min="3" :step="1" size="small" controls-position="right" style="width: 90px" />
                <span>秒</span>
              </div>
            </template>
            <template v-if="tool.action === 'harvest' || tool.action === 'monitor'">
              <div class="tool-note">⚠ 会驱动已连接的手机自动翻页——请先解锁手机、自动锁定设为「永不」</div>
              <div class="tool-inline"><span class="tool-lbl">平台</span></div>
              <el-checkbox-group v-model="tool.apps" size="small">
                <el-checkbox-button v-for="p in TOOL_APPS" :key="p" :value="p">{{ PLATFORM_NAME[p] ?? p }}</el-checkbox-button>
              </el-checkbox-group>
              <div class="tool-inline"><span class="tool-lbl">行程类型</span><span v-if="tool.apps.length > 1" class="tool-hint">多平台按顺序逐个执行</span></div>
              <el-checkbox-group v-if="tool.action === 'harvest'" v-model="tool.modes" size="small">
                <el-checkbox-button v-for="m in TOOL_MODES" :key="m.value" :value="m.value">{{ m.label }}</el-checkbox-button>
              </el-checkbox-group>
              <el-checkbox-group v-else v-model="tool.sources" size="small">
                <el-checkbox-button v-for="m in TOOL_MODES" :key="m.value" :value="m.value">{{ m.label }}</el-checkbox-button>
              </el-checkbox-group>
              <div class="tool-note">不支持的组合自动跳过：哈啰的「同城」即其余平台的「市内」；「临时路线」= 发布行程后的顺路单页（四家均已适配）；「常用路线」会自动逐条切换路线芯片采集</div>
            </template>
            <template v-if="tool.action === 'harvest'">
              <div class="slider-row">
                <span class="lbl">顺路度≥</span>
                <el-slider v-model="tool.minMatchHarvest" :min="0" :max="100" :step="5" size="small" :show-tooltip="false" style="flex: 1" />
                <span class="val">{{ tool.minMatchHarvest }}</span>
                <el-checkbox v-model="tool.noDetails" size="small">不进详情</el-checkbox>
              <el-checkbox v-model="tool.notifyCapture" size="small">同时读取通知</el-checkbox>
              </div>
            </template>
            <template v-if="tool.action === 'monitor'">
              <div class="slider-row">
                <span class="lbl">顺路度≥</span>
                <el-slider v-model="tool.minMatchMonitor" :min="0" :max="100" :step="5" size="small" :show-tooltip="false" style="flex: 1" />
                <span class="val">{{ tool.minMatchMonitor }}</span>
              </div>
              <div class="tool-note">0 = 记录全部（动态统计要看所有单）；设门槛后低于它的单不进观测，仅对显示顺路度的来源（临时路线/常用路线）生效</div>
              <div class="tool-inline">
                <span>间隔</span><el-input-number v-model="tool.interval" :min="0" :step="30" size="small" controls-position="right" style="width: 90px" />
                <span>秒（0=连续）</span>
                <span>秒</span>
                <span>轮数</span><el-input-number v-model="tool.sweeps" :min="1" size="small" controls-position="right" style="width: 70px" />
                <el-checkbox v-model="tool.notifyCapture" size="small">同时读取通知</el-checkbox>
              </div>
            </template>
            <div class="tool-inline">
              <el-button size="small" type="primary" :disabled="runState.running" @click="startRun">运行</el-button>
              <el-button size="small" :disabled="!runState.running" @click="stopRun">停止</el-button>
              <el-button v-if="!runState.running && runState.action === 'report'" size="small" type="success" @click="openReport">打开报告</el-button>
              <el-button v-if="!runState.running && runState.action === 'audit'" size="small" type="success" @click="openAudit">打开核对页</el-button>
              <el-button size="small" link type="primary" @click="openReport">统计报告</el-button>
              <el-button size="small" link type="primary" @click="openAudit">核对页</el-button>
            </div>
            <pre class="run-log">{{ runState.lines.slice(-14).join('; ') || (runState.running ? '启动中…' : '（空闲）') }}</pre>
          </div>
        </el-collapse-item>
      </el-collapse>
      <div class="list">
        <div
          v-for="o in filtered" :key="o.id"
          class="order-card" :class="{ picked: selectedId === o.id, 'blocked-card': o.blocked }"
          :style="{ borderLeftColor: PLATFORM_COLOR[o.platform] }"
          @click="onSelect(o)"
        >
          <div class="head">
            <span class="oid">#{{ o.id }}</span>
            <span class="plat">{{ PLATFORM_NAME[o.platform] ?? o.platform }} · {{ o.sources.map((s) => SOURCE_NAME[s] ?? s).join('/') }}</span>
            <span class="price">{{ fmt(o) }}</span>
          </div>
          <div class="depart">{{ o.depart_start.slice(5, 16) }}<template v-if="o.depart_end"> ~ {{ o.depart_end.slice(11, 16) }}</template>
            <span v-if="o.seat"> · {{ o.seat }}</span>
            <span v-if="o.order_mileage_km"> · {{ o.order_mileage_km }}km</span>
            <span v-if="observedMin(o)"> · 存活 {{ observedMin(o) }} 分</span>
            <span v-if="o.first_seen" class="cap"> · 采集 {{ o.first_seen.slice(5, 16) }}</span>
          </div>
          <div class="route-line">上车 {{ o.origin }}</div>
          <div class="route-line">下车 {{ o.dest }}</div>
          <div v-if="selectedId === o.id" class="card-actions">
            <el-button size="small" @click="openRelocate(o, 'pickup')">重定位上车</el-button>
            <el-button size="small" @click="openRelocate(o, 'dropoff')">重定位下车</el-button>
            <el-button v-if="!o.blocked" size="small" type="danger" plain @click="setBlock(o, true)">屏蔽此单</el-button>
            <el-button v-else size="small" @click="setBlock(o, false)">取消屏蔽</el-button>
          </div>
        </div>
        <div v-if="!filtered.length && data" class="empty">没有符合条件的订单</div>
</div>
    </aside>
    <div class="map-wrap">
      <MapContainer ref="mapRef" class="map-box" />
      <div class="legend">
        <span v-for="(color, p) in PLATFORM_COLOR" :key="p" v-show="platformsPresent.includes(p)">
          <i :style="{ background: color }" />{{ PLATFORM_NAME[p] }}
        </span>
        <div class="note">实线 = 真实驾车路线 · 虚线 = 直线示意 · 点左侧列表可高亮单条</div>
      </div>
      <el-button class="reset" size="small" @click="resetView">复位视图</el-button>
    </div>
    <el-drawer v-model="reportVisible" size="100%" title="顺风车订单统计报告" destroy-on-close>
      <iframe :src="reportBlobUrl" class="report-frame"></iframe>
    </el-drawer>
    <el-drawer v-model="auditVisible" size="100%" title="订单采集核对页" destroy-on-close>
      <iframe :src="auditBlobUrl" class="report-frame"></iframe>
    </el-drawer>
    <el-dialog v-model="reloc.visible" :title="`重定位${reloc.side === 'pickup' ? '上车' : '下车'}点`" width="520px">
      <div class="reloc-form">
        <el-input v-model="reloc.q" placeholder="地点关键词" clearable @keyup.enter="doSearch" />
        <div class="reloc-city">
          <el-input v-model="reloc.city" placeholder="城市（如 马鞍山）" style="width: 160px" clearable />
          <span class="reloc-hint">留空 = 全国搜索。订单地点在外市时，默认城市限定会搜出别的城市的同名点</span>
        </div>
        <el-button size="small" type="primary" :loading="reloc.loading" @click="doSearch">搜索</el-button>
        <div v-if="reloc.results.length" class="reloc-results">
          <div v-for="(p, i) in reloc.results" :key="i" class="reloc-item" @click="applyReloc(p)">
            <b>{{ p.name }}</b>
            <span class="reloc-addr">{{ p.address }}</span>
          </div>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.collected-view { display: flex; height: calc(100vh - 56px); }
.panel { width: 340px; border-right: 1px solid var(--el-border-color); display: flex; flex-direction: column; padding: 10px; gap: 8px; height: 100%; overflow-y: auto; }
.stats { font-size: 13px; color: #666; }
.filters { display: flex; flex-direction: column; gap: 6px; }
.filters .row { display: flex; align-items: center; gap: 8px; font-size: 13px; color: #555; }
.hub-row { display: flex; align-items: center; gap: 8px; }
.hub-row .el-checkbox { margin-right: 0; }
.hub-unit { color: #888; font-size: 12px; }
.hub-note { color: #999; font-size: 12px; margin-top: -2px; }
.hub-note b { color: #e6a23c; }
.hub-stats { color: #999; font-size: 12px; margin-top: 2px; }
.tools { margin: 0; }
.tools :deep(.el-collapse-item__header) { font-size: 13px; color: #555; }
.tool-form { display: flex; flex-direction: column; gap: 6px; font-size: 13px; }
.tool-note { color: #e6a23c; font-size: 12px; }
.tool-inline { display: flex; align-items: center; gap: 6px; color: #555; font-size: 12px; }
.tool-lbl { font-size: 12px; color: #555; }
.tool-hint { font-size: 11px; color: #999; }
.reloc-form { display: flex; flex-direction: column; gap: 8px; }
.reloc-city { display: flex; align-items: center; gap: 8px; }
.reloc-hint { font-size: 12px; color: #999; }
.reloc-results { max-height: 260px; overflow-y: auto; border-top: 1px solid var(--el-border-color); }
.reloc-item { padding: 6px 4px; border-bottom: 1px solid var(--el-border-lighter-color); cursor: pointer; font-size: 13px; }
.reloc-item:hover { background: var(--el-fill-color-light); }
.reloc-addr { display: block; font-size: 12px; color: #999; }
.cap { color: #999; }
.oid { color: #999; font-variant-numeric: tabular-nums; margin-right: 4px; }
.report-link { font-size: 12px; color: #409eff; margin-left: 8px; }
.run-log { background: #f5f7fa; border-radius: 6px; padding: 6px 8px; font-size: 11px; line-height: 1.5; max-height: 140px; overflow: auto; white-space: pre-wrap; word-break: break-all; margin: 0; }
.time-axis { border-top: 1px dashed var(--el-border-color); padding-top: 8px; }
.ta-head { display: flex; align-items: center; gap: 6px; font-size: 13px; color: #555; margin-bottom: 6px; }
.ta-count { color: #409eff; font-size: 12px; }
.time-axis :deep(.el-slider) { margin: 4px 8px 18px; }
.time-axis :deep(.el-slider__marks-text) { font-size: 10px; margin-top: 12px; }
.list { flex: none; }
.order-card { border: 1px solid #e4e7ed; border-left: 3px solid #ccc; border-radius: 6px; padding: 8px 10px; margin-bottom: 8px; cursor: pointer; font-size: 13px; }
.order-card:hover { background: #f5f7fa; }
.order-card.picked { background: #ecf5ff; border-color: #409eff; }
.order-card.blocked-card { opacity: 0.55; }
.card-actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.slider-row { display: flex; align-items: center; gap: 8px; }
.slider-row .lbl { font-size: 12px; color: #555; white-space: nowrap; }
.slider-row .val { font-size: 12px; color: #409eff; white-space: nowrap; min-width: 44px; text-align: right; }
.tool-form :deep(.el-slider) { flex: 1; }
.head { display: flex; justify-content: space-between; gap: 8px; }
.plat { color: #909399; font-size: 12px; }
.price { color: #ff6a00; font-weight: 600; }
.depart { color: #606266; font-size: 12px; margin: 2px 0; }
.route-line { color: #303133; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.empty { color: #999; text-align: center; padding: 20px 0; }
.map-wrap { flex: 1; position: relative; }
.map-box { width: 100%; height: 100%; }
.legend { position: absolute; bottom: 12px; left: 12px; background: rgba(255,255,255,.92); border-radius: 6px; padding: 6px 10px; font-size: 12px; color: #555; box-shadow: 0 1px 4px rgba(0,0,0,.15); }
.legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 4px; vertical-align: -1px; }
.legend span { margin-right: 10px; }
.legend .note { color: #999; font-size: 11px; margin-top: 4px; }
.reset { position: absolute; top: 10px; right: 12px; }
.report-frame { width: 100%; height: calc(100vh - 55px); border: none; }
@media (max-width: 768px) {
  .collected-view { flex-direction: column; }
  .panel { width: 100%; max-height: 45vh; border-right: none; border-bottom: 1px solid var(--el-border-color); overflow-y: auto; }
  .map-wrap { flex: 1; min-height: 40vh; }
}
</style>
