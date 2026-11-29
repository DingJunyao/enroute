<script setup lang="ts">
/** 地点/坐标选择器：从已存地点选、POI 搜索、地图点选三合一。 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Search, Location } from '@element-plus/icons-vue'
import { searchPlaces } from '../api'
import type { PoiItem } from '../types'
import { useConfigStore } from '../stores/config'
import { usePlacesStore } from '../stores/places'
import { cancelPick, isPicking, onPickStateChange, requestPick } from '../map/pickManager'

export interface PickedPoint {
  name: string
  lng: number | null
  lat: number | null
}

const props = defineProps<{
  modelValue: PickedPoint | null
  label?: string
  /** 已确认后仍允许通过下拉/搜索/点选重新选择 */
  allowReselect?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: PickedPoint | null): void
}>()

const config = useConfigStore()
const places = usePlacesStore()

// 地点数据可能尚未加载（本组件可出现在任意页面）
if (!places.loaded) places.fetch()

const keyword = ref('')
const searching = ref(false)
const options = ref<PoiItem[]>([])
const picking = ref(isPicking())

onPickStateChange(() => {
  picking.value = isPicking() && isMine()
})

let myToken = false
function isMine() {
  return myToken
}

const searchAvailable = computed(() => !config.effective.is_demo && !!config.effective.routing_provider)

/** 已点选/搜索得到、但不是已存地点的坐标，用一个占位值显示当前名称 */
const CURRENT_PLACE_VALUE = -1

const currentPlaceId = computed(() => {
  const m = props.modelValue
  if (!m || m.lng == null || m.lat == null) return undefined
  return places.items.find((p) => p.name === m.name && p.lng === m.lng && p.lat === m.lat)?.id
})

const selectValue = computed(() => {
  if (!props.modelValue) return undefined
  return currentPlaceId.value ?? CURRENT_PLACE_VALUE
})

const selectablePlaces = computed(() =>
  places.items.filter((p) => p.lng != null && p.lat != null && p.id !== currentPlaceId.value),
)

function set(v: PickedPoint | null) {
  emit('update:modelValue', v)
}

function selectPlace(id: number) {
  const p = places.items.find((x) => x.id === id)
  if (!p || p.lng == null || p.lat == null) {
    ElMessage.warning('该地点尚未设置坐标，请先在地点页完成设置')
    return
  }
  set({ name: p.name, lng: p.lng, lat: p.lat })
}

watch(keyword, async (q) => {
  if (!q || q.length < 2 || !searchAvailable.value) {
    options.value = []
    return
  }
  searching.value = true
  try {
    const res = await searchPlaces({ q, city: config.defaults.city || undefined })
    options.value = res.results
  } catch (err: any) {
    ElMessage.warning(err.message || '搜索失败')
    options.value = []
  } finally {
    searching.value = false
  }
})

function choosePoi(poi: PoiItem) {
  set({ name: poi.name, lng: poi.lng, lat: poi.lat })
  keyword.value = ''
  options.value = []
}

function startPick() {
  if (picking.value) {
    cancelPick()
    myToken = false
    picking.value = false
    return
  }
  myToken = true
  picking.value = true
  requestPick((lng, lat) => {
    picking.value = false
    myToken = false
    const name = props.modelValue?.name || `${lng.toFixed(5)}, ${lat.toFixed(5)}`
    set({ name, lng, lat })
  })
}

function clear() {
  set(null)
}
</script>

<template>
  <div class="place-picker">
    <div class="field-row">
      <span class="field-label">{{ label || '地点' }}</span>
      <el-select
        :model-value="selectValue"
        :placeholder="modelValue ? '重新选择地点' : '从已存地点选择'"
        size="small"
        style="flex: 1"
        filterable
        :disabled="!!modelValue && !allowReselect"
        @change="(id: number) => selectPlace(id)"
      >
        <el-option
          v-if="modelValue && currentPlaceId == null"
          :label="modelValue.name"
          :value="CURRENT_PLACE_VALUE"
          disabled
        />
        <el-option
          v-for="p in selectablePlaces"
          :key="p.id"
          :label="p.name"
          :value="p.id"
        />
      </el-select>
      <el-button size="small" :icon="Location" :type="picking ? 'primary' : 'default'" @click="startPick">
        {{ picking ? '取消' : '点选' }}
      </el-button>
      <el-button v-if="modelValue" size="small" text type="danger" @click="clear">清除</el-button>
    </div>
    <div v-if="modelValue" class="coord-line">
      {{ modelValue.lng!.toFixed(5) }}, {{ modelValue.lat!.toFixed(5) }}
    </div>
    <div v-if="!modelValue || allowReselect" class="search-line">
      <el-input
        v-model="keyword"
        size="small"
        placeholder="搜索 POI（需配置服务商 key）"
        :prefix-icon="Search"
        :disabled="!searchAvailable"
        clearable
        style="flex: 1"
      />
    </div>
    <div v-if="options.length" class="poi-list">
      <div v-for="poi in options" :key="poi.name + poi.lng" class="poi-item" @click="choosePoi(poi)">
        <div class="poi-name">{{ poi.name }}</div>
        <div class="poi-addr">{{ poi.address }}</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.place-picker { margin-bottom: 12px; position: relative; }
.coord-line { font-size: 12px; color: var(--el-text-color-secondary); padding-left: 96px; margin-top: -4px; }
.search-line { display: flex; gap: 6px; padding-left: 96px; }
.poi-list {
  position: absolute;
  z-index: 900;
  width: calc(100% - 96px);
  left: 96px;
  top: 100%;
  max-height: 240px;
  overflow-y: auto;
  padding: 4px;
  background: #fff;
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
  box-shadow: 0 4px 12px rgba(0,0,0,.12);
}
.poi-item { padding: 6px 8px; cursor: pointer; border-radius: 4px; }
.poi-item:hover { background: var(--el-fill-color-light); }
.poi-name { font-size: 13px; }
.poi-addr { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
