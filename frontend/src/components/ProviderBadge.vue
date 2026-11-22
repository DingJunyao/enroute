<script setup lang="ts">
import { computed } from 'vue'
import { useConfigStore } from '../stores/config'
import { POLICY_LABELS } from '../utils/format'

const config = useConfigStore()

const providerLabel = computed(() => {
  const eff = config.effective
  if (eff.is_demo) return '演示模式（估算数据）'
  const pid = eff.routing_provider
  const label: Record<string, string> = { amap: '高德', baidu: '百度', tencent: '腾讯', mock: '演示' }
  return `数据源：${(pid && label[pid]) || pid || '—'}`
})

const providerTag = computed(() => (config.effective.is_demo ? 'warning' : 'success'))
</script>

<template>
  <div style="display: flex; align-items: center; gap: 8px">
    <el-tag v-if="config.effective.is_demo" type="warning" effect="plain" size="small">
      {{ providerLabel }} · 在设置页填入服务商 key 后出真实数据
    </el-tag>
    <el-tag v-else :type="providerTag" effect="plain" size="small">{{ providerLabel }}</el-tag>
  </div>
</template>
