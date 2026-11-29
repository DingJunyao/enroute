<script setup lang="ts">
/** 路由避让条件勾选：避开收费/轮渡/高速。 */
import type { AvoidOptions } from '../types'

const props = defineProps<{
  modelValue: AvoidOptions
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: AvoidOptions): void
}>()

function update(key: keyof AvoidOptions, value: unknown) {
  emit('update:modelValue', { ...props.modelValue, [key]: !!value })
}
</script>

<template>
  <div class="avoid-row">
    <span class="avoid-label">避让</span>
    <el-checkbox :model-value="modelValue.tolls" size="small" @change="(v: unknown) => update('tolls', v)">避开收费</el-checkbox>
    <el-checkbox :model-value="modelValue.ferry" size="small" @change="(v: unknown) => update('ferry', v)">避开轮渡</el-checkbox>
    <el-checkbox :model-value="modelValue.highway" size="small" @change="(v: unknown) => update('highway', v)">避开高速</el-checkbox>
  </div>
</template>

<style scoped>
.avoid-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 6px 0; }
.avoid-label { min-width: 60px; font-size: 12px; color: var(--el-text-color-regular); }
.avoid-row :deep(.el-checkbox) { margin-right: 0; }
</style>
