<script setup lang="ts">
/** 地点管理：家/公司/商场等常用点的增删改查，地图点选定坐标。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Delete, Edit, MapLocation } from '@element-plus/icons-vue'
import { usePlacesStore } from '../stores/places'
import type { Place } from '../types'
import MapContainer from '../components/MapContainer.vue'
import { cancelPick, requestPick } from '../map/pickManager'
import type { OverlaySpec } from '../map'

const places = usePlacesStore()
const mapRef = ref<InstanceType<typeof MapContainer> | null>(null)
const pickingFor = ref<'dialog' | null>(null)

const dialog = reactive({
  visible: false,
  saving: false,
  id: null as number | null,
  name: '',
  address: '',
  notes: '',
  lng: null as number | null,
  lat: null as number | null,
})

onMounted(async () => {
  await places.fetch()
  renderMarkers()
  // 地图点击：正在编辑对话框时填充坐标，否则提示
  mapRef.value?.onClick((pos) => {
    if (dialog.visible || pickingFor.value === 'dialog') {
      dialog.lng = pos.lng
      dialog.lat = pos.lat
      pickingFor.value = null
      if (!dialog.name) {
        dialog.name = `${pos.lng.toFixed(5)}, ${pos.lat.toFixed(5)}`
      }
    }
  })
  if (places.located.length) {
    setTimeout(() => mapRef.value?.fitPoints(places.located.map((p) => ({ lng: p.lng!, lat: p.lat! }))), 400)
  }
})

const markers = computed<OverlaySpec[]>(() =>
  places.items
    .filter((p) => p.lng != null && p.lat != null)
    .map((p) => ({
      kind: 'marker',
      group: 'places',
      id: String(p.id),
      pos: { lng: p.lng!, lat: p.lat! },
      opts: { label: p.name, color: p.name.includes('家') ? '#f56c6c' : p.name.includes('公司') ? '#409eff' : '#e6a23c' },
    })),
)

function renderMarkers() {
  mapRef.value?.setOverlays('places', markers.value)
}

// 对话框里选中的坐标实时上图，避免"只有数字、看不到点"
const draftMarkers = computed<OverlaySpec[]>(() => {
  if (!dialog.visible || dialog.lng == null || dialog.lat == null) return []
  return [
    {
      kind: 'marker',
      group: 'draft',
      id: 'draft',
      pos: { lng: dialog.lng, lat: dialog.lat },
      opts: { label: dialog.id ? '新位置' : '新地点', color: '#f56c6c' },
    },
  ]
})

watch(draftMarkers, (specs) => mapRef.value?.setOverlays('draft', specs), { deep: true })

function openCreate() {
  Object.assign(dialog, { visible: true, id: null, name: '', address: '', notes: '', lng: null, lat: null })
}

function openEdit(p: Place) {
  Object.assign(dialog, {
    visible: true,
    id: p.id,
    name: p.name,
    address: p.address,
    notes: p.notes,
    lng: p.lng,
    lat: p.lat,
  })
}

function startPick() {
  if (pickingFor.value) {
    cancelPick()
    pickingFor.value = null
    return
  }
  pickingFor.value = 'dialog'
  requestPick((lng, lat) => {
    dialog.lng = lng
    dialog.lat = lat
    if (!dialog.name) dialog.name = `${lng.toFixed(5)}, ${lat.toFixed(5)}`
  })
}

async function save() {
  if (!dialog.name.trim()) {
    ElMessage.warning('请填写地点名称')
    return
  }
  dialog.saving = true
  try {
    const data = { name: dialog.name.trim(), address: dialog.address, notes: dialog.notes, lng: dialog.lng, lat: dialog.lat }
    if (dialog.id) await places.update(dialog.id, data)
    else await places.create(data)
    dialog.visible = false
    renderMarkers()
    if (dialog.lng != null && dialog.lat != null) mapRef.value?.setCenter({ lng: dialog.lng, lat: dialog.lat }, 14)
    ElMessage.success('已保存')
  } catch (err: any) {
    ElMessage.error(err.message)
  } finally {
    dialog.saving = false
  }
}

async function remove(p: Place) {
  await ElMessageBox.confirm(`删除地点「${p.name}」？`, '确认', { type: 'warning' })
  await places.remove(p.id)
  renderMarkers()
  ElMessage.success('已删除')
}

async function seedDefaults() {
  await places.create({ name: '家', notes: '预置：请在地图上补坐标' })
  await places.create({ name: '公司', notes: '预置：请在地图上补坐标' })
  renderMarkers()
  ElMessage.success('已添加「家 / 公司」，请点击编辑补坐标')
}
</script>

<template>
  <div class="view-shell">
    <div class="view-side">
      <div class="card">
        <div style="display: flex; align-items: center; justify-content: space-between">
          <h3 class="card-title" style="margin: 0">我的地点</h3>
          <el-button type="primary" size="small" :icon="Plus" @click="openCreate">添加地点</el-button>
        </div>
      </div>

      <el-empty
        v-if="places.items.length === 0"
        description="还没有地点"
        style="background: #fff; border-radius: 6px; padding: 20px 0"
      >
        <el-button type="primary" @click="seedDefaults">预置「家 / 公司」</el-button>
      </el-empty>

      <div v-for="p in places.items" :key="p.id" class="card place-card">
        <div class="place-row">
          <div class="place-info">
            <div class="place-name">
              <span class="dot" :style="{ background: p.name.includes('家') ? '#f56c6c' : p.name.includes('公司') ? '#409eff' : '#e6a23c' }"></span>
              {{ p.name }}
              <el-tag v-if="p.lng == null" size="small" type="warning" effect="plain">缺坐标</el-tag>
            </div>
            <div class="place-addr">{{ p.address || (p.lng != null ? `${p.lng.toFixed(5)}, ${p.lat!.toFixed(5)}` : '未设置坐标') }}</div>
            <div v-if="p.notes" class="place-notes">{{ p.notes }}</div>
          </div>
          <div class="place-actions">
            <el-button size="small" text :icon="Edit" @click="openEdit(p)" />
            <el-button size="small" text type="danger" :icon="Delete" @click="remove(p)" />
          </div>
        </div>
      </div>
    </div>

    <MapContainer ref="mapRef">
      <div class="map-tip">
        <el-icon style="vertical-align: -2px"><MapLocation /></el-icon>
        点击地图空白处添加/修改坐标；点击标记编辑地点
      </div>
    </MapContainer>

    <el-dialog
      v-model="dialog.visible"
      :title="dialog.id ? '编辑地点' : '添加地点'"
      width="440px"
      :modal="false"
      modal-penetrable
      :close-on-click-modal="false"
      class="place-dialog"
    >
      <div class="field-row">
        <span class="field-label">名称</span>
        <el-input v-model="dialog.name" placeholder="如：家 / 公司 / 万达广场" style="flex: 1" />
      </div>
      <div class="field-row">
        <span class="field-label">地址</span>
        <el-input v-model="dialog.address" placeholder="选填" style="flex: 1" />
      </div>
      <div class="field-row">
        <span class="field-label">备注</span>
        <el-input v-model="dialog.notes" placeholder="选填" style="flex: 1" />
      </div>
      <div class="field-row">
        <span class="field-label">坐标</span>
        <span style="flex: 1; font-size: 13px">
          {{ dialog.lng != null ? `${dialog.lng.toFixed(5)}, ${dialog.lat!.toFixed(5)}` : '未设置' }}
        </span>
        <el-button size="small" :type="pickingFor ? 'primary' : 'default'" :icon="MapLocation" @click="startPick">
          {{ pickingFor ? '点击地图…' : '地图点选' }}
        </el-button>
      </div>
      <template #footer>
        <el-button @click="dialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="dialog.saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.place-card { padding: 12px; }
.place-row { display: flex; justify-content: space-between; gap: 8px; }
.place-name { font-weight: 600; font-size: 14px; display: flex; align-items: center; gap: 6px; }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.place-addr { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 2px; }
.place-notes { font-size: 12px; color: var(--el-text-color-secondary); font-style: italic; }
.place-actions { flex-shrink: 0; display: flex; align-items: center; }
</style>
