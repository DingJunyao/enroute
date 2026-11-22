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

const places = usePlacesStore()
const config = useConfigStore()
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const originId = ref<number | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const policy = ref<Policy>('time')
const radiiKm = ref<string>('4, 8, 14')
const metricOn = reactive({ time: true, distance: false, cost: false })
const levelsText = reactive({ time: '15,30,45,60', distance: '5,10,20,50', cost: '5,10,20,50' })

const running = ref(false)
const progress = ref(0)
const current = ref<AnalysisFull | null>(null)
const history = ref<AnalysisSummary[]>([])
const queryTip = ref<QueryPointResult | null>(null)

const origin = computed(() => places.items.find((p) => p.id === originId.value) || null)
const canRun = computed(() => !!(origin.value && origin.value.lng != null))

const METRIC_META = {
  time: { label: '等时间线', unit: '分钟', group: 'contour-time', palette: ['#67c23a', '#3fb27f', '#409eff', '#b37ae0', '#e6a23c', '#f56c6c'] },
  distance: { label: '等距离线', unit: 'km', group: 'contour-distance', palette: ['#9a6dd7', '#7b5cc7', '#5a8fd9', '#4aa8c9', '#3fc9a9', '#59d97c'] },
  cost: { label: '等成本线', unit: '元', group: 'contour-cost', palette: ['#f56c6c', '#f0794a', '#e6a23c', '#d9b13b', '#b3c23b', '#8fc23b'] },
} as const

onMounted(async () => {
  await Promise.all([places.fetch(), config.fetch(), refreshHistory()])
  if (!originId.value) {
    const home = places.items.find((p) => p.name.includes('家') && p.lng != null)
    originId.value = home?.id ?? places.located[0]?.id ?? null
  }
  mapRef.value?.onClick((pos) => onMapClick(pos.lng, pos.lat))
})

async function refreshHistory() {
  history.value = await listAnalyses()
}

watch(originId, () => {
  current.value = null
  clearContours()
})

function parseLevels(text: string, metric: keyof typeof METRIC_META): number[] {
  const nums = text
    .split(/[,，\s]+/)
    .map((s) => parseFloat(s))
    .filter((n) => !isNaN(n) && n > 0)
  if (metric === 'time') return nums.map((n) => n * 60).sort((a, b) => a - b)
  if (metric === 'distance') return nums.map((n) => n * 1000).sort((a, b) => a - b)
  return nums.sort((a, b) => a - b)
}

function levelsToText(metric: keyof typeof METRIC_META, levels: number[]) {
  if (metric === 'time') return levels.map((v) => Math.round(v / 60)).join(', ')
  if (metric === 'distance') return levels.map((v) => Math.round(v / 1000)).join(', ')
  return levels.join(', ')
}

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
  const radii = radiiKm.value
    .split(/[,，\s]+/)
    .map(parseFloat)
    .filter((n) => !isNaN(n) && n > 0)
  if (radii.length < 2) {
    ElMessage.warning('采样半径至少两个圈')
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
      time_levels: parseLevels(levelsText.time, 'time'),
      distance_levels: parseLevels(levelsText.distance, 'distance'),
      cost_levels: parseLevels(levelsText.cost, 'cost'),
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
  // 同步表单参数与该分析一致
  const p = current.value.params
  policy.value = p.policy || 'time'
  radiiKm.value = (p.radii_km || []).join(', ')
  if (p.depart_at) {
    departMode.value = 'custom'
    departAt.value = p.depart_at
  } else {
    departMode.value = 'now'
  }
  levelsText.time = levelsToText('time', p.levels?.time || [])
  levelsText.distance = levelsToText('distance', p.levels?.distance || [])
  levelsText.cost = levelsToText('cost', p.levels?.cost || [])
  metricOn.time = true
  renderContours()
  mapRef.value?.setCenter({ lng: current.value.origin_lng, lat: current.value.origin_lat }, 12)
}

async function applyLevels() {
  if (!current.value) return
  try {
    current.value = await recontourAnalysis(current.value.id, {
      time: parseLevels(levelsText.time, 'time'),
      distance: parseLevels(levelsText.distance, 'distance'),
      cost: parseLevels(levelsText.cost, 'cost'),
    })
    renderContours()
    ElMessage.success('等值线已按新阈值重绘（零 API 成本）')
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

const contourSpecs = computed(() => {
  if (!current.value) return []
  const result = current.value.result
  const specs: Array<{ metric: keyof typeof METRIC_META; specs: OverlaySpec[] }> = []
  for (const metric of Object.keys(METRIC_META) as Array<keyof typeof METRIC_META>) {
    if (!metricOn[metric]) continue
    const meta = METRIC_META[metric]
    const key = `${metric}_contours` as 'time_contours'
    const items = result.contours[key] || []
    const list: OverlaySpec[] = []
    // 从高到低绘制，内圈盖在外圈上
    for (const item of [...items].sort((a, b) => b.level - a.level)) {
      const color = meta.palette[Math.min(meta.palette.length - 1, items.findIndex((x) => x.level === item.level))]
      item.rings.forEach((ring, ri) => {
        list.push({
          kind: 'polygon',
          group: meta.group,
          id: `${metric}-${item.level}-${ri}`,
          points: ring.map(([lng, lat]) => ({ lng, lat })),
          opts: {
            color,
            fillColor: color,
            fillOpacity: 0.14,
            weight: 1.5,
            opacity: 0.85,
          },
        })
      })
    }
    specs.push({ metric, specs: list })
  }
  return specs
})

function renderContours() {
  for (const { metric, specs } of contourSpecs.value) {
    mapRef.value?.setOverlays(METRIC_META[metric].group, specs)
  }
  const o = current.value?.result?.origin
  if (o) {
    mapRef.value?.setOverlays('origin', [
      { kind: 'marker', group: 'origin', id: 'origin', pos: o, opts: { label: current.value?.origin_name || '起点', color: '#f56c6c' } },
    ])
  }
}

watch(metricOn, () => {
  if (current.value) renderContours()
})

async function onMapClick(lng: number, lat: number) {
  if (!current.value) return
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

function levelColor(metric: keyof typeof METRIC_META, index: number) {
  const palette = METRIC_META[metric].palette
  return palette[Math.min(palette.length - 1, index)]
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
          <span class="field-label">采样半径</span>
          <el-input v-model="radiiKm" size="small" placeholder="km，逗号分隔，如 4, 8, 14" style="flex: 1" />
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
        <div v-for="m in ['time', 'distance', 'cost']" :key="m" class="metric-row">
          <el-checkbox v-model="metricOn[m as keyof typeof metricOn]">{{ METRIC_META[m as keyof typeof METRIC_META].label }}</el-checkbox>
          <el-input
            v-model="levelsText[m as keyof typeof levelsText]"
            size="small"
            :placeholder="`单位：${METRIC_META[m as keyof typeof METRIC_META].unit}，逗号分隔`"
          />
        </div>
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
      <div v-if="current" class="legend">
        <template v-for="m in (Object.keys(METRIC_META) as Array<keyof typeof METRIC_META>).filter((k) => metricOn[k])" :key="m">
          <div class="legend-title">{{ METRIC_META[m].label }}</div>
          <div v-for="(item, i) in (current.result.contours[`${m}_contours` as 'time_contours'] || [])" :key="item.level" class="legend-item">
            <span class="legend-swatch" :style="{ background: levelColor(m, i) }"></span>
            {{ levelLabel(m, item.level) }}
          </div>
        </template>
      </div>
    </MapContainer>
  </div>
</template>

<style scoped>
.metric-row { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.metric-row .el-checkbox { width: 110px; flex-shrink: 0; }
.history-item { padding: 8px 10px; border: 1px solid var(--el-border-color-lighter); border-radius: 6px; margin-bottom: 6px; cursor: pointer; position: relative; }
.history-item.active { border-color: var(--el-color-primary); background: var(--el-color-primary-light-9); }
.history-label { font-size: 13px; font-weight: 600; padding-right: 120px; }
.history-meta { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; }
.history-actions { position: absolute; right: 8px; top: 8px; }
.legend-title { font-weight: 600; margin: 6px 0 2px; }
</style>
