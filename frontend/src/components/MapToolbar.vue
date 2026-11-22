<script setup lang="ts">
import { computed } from 'vue'
import { ElMessage } from 'element-plus'
import { useConfigStore } from '../stores/config'
import { TILE_SOURCES } from '../map'

const config = useConfigStore()

const engine = computed({
  get: () => config.defaults.display_engine,
  set: async (v: string) => {
    if (v === 'amap' && !config.providerViews.amap?.jsapi_ready) {
      ElMessage.warning('未配置高德 JSAPI key（设置页填写后可用），继续使用 Leaflet')
      return
    }
    await config.saveConfig({ defaults: { ...config.defaults, display_engine: v } })
  },
})

const tileSource = computed({
  get: () => config.defaults.tile_source,
  set: async (v: string) => {
    if (v === 'tianditu' && !config.defaults.tianditu_tk) {
      ElMessage.warning('天地图需要 tk，请在设置页填写「天地图 tk」')
      return
    }
    await config.saveConfig({ defaults: { ...config.defaults, tile_source: v } })
  },
})
</script>

<template>
  <div class="map-toolbar">
    <el-select v-model="engine" size="small" style="width: 128px">
      <el-option label="Leaflet 瓦片" value="leaflet" />
      <el-option label="高德 JSAPI" value="amap" />
    </el-select>
    <el-select v-if="engine === 'leaflet'" v-model="tileSource" size="small" style="width: 150px">
      <el-option v-for="s in TILE_SOURCES" :key="s.id" :value="s.id" :label="s.label" />
    </el-select>
  </div>
</template>

<style scoped>
.map-toolbar {
  position: absolute;
  right: 12px;
  top: 12px;
  z-index: 600;
  display: flex;
  gap: 6px;
}
</style>
