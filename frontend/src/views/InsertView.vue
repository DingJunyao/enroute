<script setup lang="ts">
/** 插入行程：在原计划两点之间插入 1~2 个途经点，评估时间/路程/成本代价。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Position, CirclePlus, Delete } from '@element-plus/icons-vue'
import MapContainer from '../components/MapContainer.vue'
import PlacePicker, { type PickedPoint } from '../components/PlacePicker.vue'
import { usePlacesStore } from '../stores/places'
import { useOrdersStore } from '../stores/orders'
import { pollJob, startInsert } from '../api'
import type { InsertResult } from '../types'
import { fmtDistance, fmtDuration, fmtMoney, fmtSigned } from '../utils/format'
import type { OverlaySpec } from '../map'

const places = usePlacesStore()
const orders = useOrdersStore()
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)

const origin = ref<PickedPoint | null>(null)
const dest = ref<PickedPoint | null>(null)
const departMode = ref<'now' | 'custom'>('now')
const departAt = ref('')
const waypoints = ref<Array<PickedPoint | null>>([null])
const running = ref(false)
const result = ref<InsertResult | null>(null)

onMounted(async () => {
  await Promise.all([places.fetch(), orders.fetch()])
  // 默认行程：家 → 公司
  const home = places.items.find((p) => p.name.includes('家') && p.lng != null)
  const company = places.items.find((p) => p.name.includes('公司') && p.lng != null)
  if (home) origin.value = { name: home.name, lng: home.lng!, lat: home.lat! }
  if (company) dest.value = { name: company.name, lng: company.lng!, lat: company.lat! }
  if (origin.value && dest.value) {
    setTimeout(() => mapRef.value?.fitPoints([{ lng: origin.value!.lng!, lat: origin.value!.lat! }, { lng: dest.value!.lng!, lat: dest.value!.lat! }]), 300)
  }
})

const canRun = computed(() => {
  if (!origin.value?.lng || !dest.value?.lng) return false
  return waypoints.value.some((w) => w?.lng != null)
})

function addSlot() {
  if (waypoints.value.length < 2) waypoints.value.push(null)
}

function removeSlot(i: number) {
  waypoints.value.splice(i, 1)
  if (waypoints.value.length === 0) waypoints.value.push(null)
  result.value = null
}

function importFromOrder(idx: number, slot: number) {
  const o = orders.items[idx]
  if (!o || o.pickup_lng == null) {
    ElMessage.warning('该订单没有上车点坐标')
    return
  }
  waypoints.value[slot] = { name: `${o.name}·上车点`, lng: o.pickup_lng, lat: o.pickup_lat! }
}

const orderOptions = computed(() =>
  orders.items.map((o, i) => ({ i, label: `${o.name}（上车：${o.pickup_name || '未设'}）` })),
)

async function run() {
  const wps = waypoints.value.filter((w) => w?.lng != null) as Array<{ name: string; lng: number; lat: number }>
  if (!origin.value?.lng || !dest.value?.lng || wps.length === 0) {
    ElMessage.warning('请设置起终点与至少一个插入点')
    return
  }
  running.value = true
  try {
    const { job_id } = await startInsert({
      origin: { name: origin.value.name, lng: origin.value.lng!, lat: origin.value.lat! },
      dest: { name: dest.value.name, lng: dest.value.lng!, lat: dest.value.lat! },
      depart_at: departMode.value === 'custom' && departAt.value ? departAt.value : null,
      waypoints: wps,
    })
    result.value = await pollJob<InsertResult>(job_id)
    drawResult()
    ElMessage.success('分析完成')
  } catch (err: any) {
    ElMessage.error(err.message || '分析失败')
  } finally {
    running.value = false
  }
}

function drawResult() {
  if (!result.value || !origin.value?.lng) return
  const specs: OverlaySpec[] = []
  if (result.value.baseline.path.length > 1) {
    specs.push({
      kind: 'polyline', group: 'insert', id: 'baseline',
      points: result.value.baseline.path.map(([lng, lat]) => ({ lng, lat })),
      opts: { color: '#909399', weight: 3, dashArray: '8,6', opacity: 0.8 },
    })
  }
  if (result.value.inserted.path.length > 1) {
    specs.push({
      kind: 'polyline', group: 'insert', id: 'inserted',
      points: result.value.inserted.path.map(([lng, lat]) => ({ lng, lat })),
      opts: { color: '#409eff', weight: 5, opacity: 0.95 },
    })
  }
  specs.push(
    { kind: 'marker', group: 'insert', id: 'o', pos: { lng: origin.value.lng!, lat: origin.value.lat! }, opts: { label: origin.value.name || '起点', color: '#f56c6c' } },
    { kind: 'marker', group: 'insert', id: 'd', pos: { lng: dest.value!.lng!, lat: dest.value!.lat! }, opts: { label: dest.value!.name || '终点', color: '#f56c6c' } },
  )
  result.value.waypoints.forEach((w, i) => {
    specs.push({ kind: 'marker', group: 'insert', id: `w${i}`, pos: { lng: w.lng, lat: w.lat }, opts: { label: `插入${i + 1}：${w.name}`, color: '#e6a23c' } })
  })
  mapRef.value?.setOverlays('insert', specs)
  const pts: any[] = [origin.value, dest.value, ...result.value.waypoints]
  setTimeout(() => mapRef.value?.fitPoints(pts.filter((p) => p?.lng != null)), 100)
}

function deltaClass(v: number, higherIsWorse = true) {
  if (v === 0) return ''
  if (higherIsWorse) return v > 0 ? 'neg' : 'pos'
  return v > 0 ? 'pos' : 'neg'
}

function wpName(i: number) {
  return result.value?.waypoints[i]?.name || `插入点${i + 1}`
}
</script>

<template>
  <div class="view-shell">
    <div class="view-side">
      <div class="card">
        <h3 class="card-title">原计划行程</h3>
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
      </div>

      <div class="card">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px">
          <h3 class="card-title" style="margin: 0">插入点（1~2 个）</h3>
          <el-button size="small" :icon="CirclePlus" :disabled="waypoints.length >= 2" @click="addSlot">加一个</el-button>
        </div>
        <div v-for="(w, i) in waypoints" :key="i" class="wp-slot">
          <PlacePicker v-model="waypoints[i]" :label="`插入点${i + 1}`" placeholder="选择或点选插入点" />
          <div class="field-row" v-if="!w">
            <span class="field-label">从订单</span>
            <el-select size="small" placeholder="导入订单上车点" style="flex: 1" @change="(idx: number) => importFromOrder(idx, i)">
              <el-option v-for="o in orderOptions" :key="o.i" :value="o.i" :label="o.label" />
            </el-select>
            <el-button size="small" text type="danger" :icon="Delete" @click="removeSlot(i)" />
          </div>
        </div>
        <el-button type="primary" style="width: 100%" :icon="Position" :loading="running" :disabled="!canRun" @click="run">
          分析插入代价
        </el-button>
      </div>

      <div v-if="result" class="card">
        <h3 class="card-title">代价对比</h3>
        <div class="compare-grid">
          <div class="cmp-col head">
            <div class="cmp-cell"></div>
            <div class="cmp-cell">直达</div>
            <div class="cmp-cell">插入后</div>
            <div class="cmp-cell">变化</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-cell">路程</div>
            <div class="cmp-cell">{{ fmtDistance(result.baseline.distance_m) }}</div>
            <div class="cmp-cell">{{ fmtDistance(result.inserted.distance_m) }}</div>
            <div class="cmp-cell" :class="deltaClass(result.deltas.distance_m)">{{ fmtSigned(result.deltas.distance_m / 1000, 1) }} km</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-cell">耗时</div>
            <div class="cmp-cell">{{ fmtDuration(result.baseline.duration_s) }}</div>
            <div class="cmp-cell">{{ fmtDuration(result.inserted.duration_s) }}</div>
            <div class="cmp-cell" :class="deltaClass(result.deltas.duration_s)">{{ fmtSigned(result.deltas.duration_s / 60, 0) }} 分</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-cell">成本</div>
            <div class="cmp-cell">{{ fmtMoney(result.baseline.cost_yuan) }}</div>
            <div class="cmp-cell">{{ fmtMoney(result.inserted.cost_yuan) }}</div>
            <div class="cmp-cell" :class="deltaClass(result.deltas.cost_yuan)">
              {{ fmtSigned(result.deltas.cost_yuan) }}
              <div class="muted">油{{ fmtSigned(result.deltas.fuel_yuan) }} + 高速{{ fmtSigned(result.deltas.toll_yuan) }}</div>
            </div>
          </div>
        </div>
        <div class="segments">
          <div class="seg-title">分段明细（{{ result.provider === 'mock' ? '演示数据' : `数据源 ${result.provider}` }}）</div>
          <div v-for="(seg, i) in result.segments" :key="i" class="seg-line">
            <b>{{ i === 0 ? '起点' : wpName(i - 1) }} → {{ i === result.segments.length - 1 ? '终点' : wpName(i) }}</b>
            ：{{ fmtDistance(seg.distance_m) }} / {{ fmtDuration(seg.duration_s) }}
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef">
      <div v-if="!result" class="map-tip">设置原行程与插入点后分析；灰虚线为直达，蓝线为插入后路线</div>
      <div v-else class="map-tip">
        <b>插入代价</b>：+{{ fmtDistance(result.deltas.distance_m) }} ·
        +{{ fmtDuration(result.deltas.duration_s) }} ·
        {{ fmtMoney(result.deltas.cost_yuan) }}
      </div>
    </MapContainer>
  </div>
</template>

<style scoped>
.wp-slot { border-bottom: 1px dashed var(--el-border-color-lighter); padding-bottom: 6px; margin-bottom: 6px; }
.compare-grid { display: flex; flex-direction: column; gap: 2px; }
.cmp-col { display: flex; gap: 2px; }
.cmp-col.head .cmp-cell { font-weight: 600; color: var(--el-text-color-secondary); }
.cmp-cell { flex: 1; background: var(--el-fill-color-light); padding: 6px 8px; border-radius: 4px; font-size: 12px; }
.cmp-col.head .cmp-cell { background: transparent; }
.pos { color: var(--el-color-success); }
.neg { color: var(--el-color-danger); }
.muted { color: var(--el-text-color-secondary); font-size: 11px; }
.segments { margin-top: 10px; font-size: 12px; }
.seg-title { font-weight: 600; margin-bottom: 4px; }
.seg-line { margin: 3px 0; color: var(--el-text-color-regular); }
</style>
