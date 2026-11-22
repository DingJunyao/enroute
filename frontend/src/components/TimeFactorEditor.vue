<script setup lang="ts">
/** 时段路况系数编辑器（工作日/周末 24 小时）。 */
import { ref, watch } from 'vue'

const props = defineProps<{ weekday: number[]; weekend: number[] }>()
const emit = defineEmits<{
  (e: 'change', weekday: number[] | null, weekend: number[] | null): void
}>()

const wd = ref<number[]>([...props.weekday])
const we = ref<number[]>([...props.weekend])

watch(
  () => [props.weekday, props.weekend],
  () => {
    wd.value = [...props.weekday]
    we.value = [...props.weekend]
  },
)

const HOURS = Array.from({ length: 24 }, (_, i) => i)

function factorClass(v: number) {
  if (v >= 1.3) return 'f-peak'
  if (v >= 1.1) return 'f-busy'
  if (v < 0.9) return 'f-free'
  return ''
}

function changed() {
  const w1 = wd.value.map((v) => Number(v) || 1)
  const w2 = we.value.map((v) => Number(v) || 1)
  emit('change', w1, w2)
}

function reset() {
  emit('change', null, null)
}
</script>

<template>
  <div class="factor-editor">
    <div v-for="(row, kind) in [{ label: '工作日', arr: wd }, { label: '周末', arr: we }]" :key="kind" class="factor-row">
      <span class="factor-label">{{ row.label }}</span>
      <div class="factor-cells">
        <div v-for="h in HOURS" :key="h" class="factor-cell">
          <input
            v-model="row.arr[h]"
            type="number"
            step="0.05"
            min="0.5"
            max="3"
            class="factor-input"
            :class="factorClass(Number(row.arr[h]))"
            @change="changed"
          />
          <span class="factor-hour">{{ h }}</span>
        </div>
      </div>
    </div>
    <div class="factor-tip">系数 = 该时段耗时 ÷ 平峰耗时。>1.3 高峰、1.1~1.3 缓行、<0.9 畅通。API 不支持未来时段路况，未来出发时间按此系数折算。</div>
    <el-button size="small" text type="primary" @click="reset">恢复内置默认</el-button>
  </div>
</template>

<style scoped>
.factor-row { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 8px; }
.factor-label { width: 44px; font-size: 12px; padding-top: 6px; flex-shrink: 0; }
.factor-cells { display: grid; grid-template-columns: repeat(12, 1fr); gap: 3px; flex: 1; }
.factor-cell { display: flex; flex-direction: column; align-items: center; }
.factor-input {
  width: 100%;
  padding: 2px 1px;
  font-size: 11px;
  text-align: center;
  border: 1px solid var(--el-border-color);
  border-radius: 3px;
}
.factor-hour { font-size: 9px; color: var(--el-text-color-secondary); }
.f-peak { border-color: #f56c6c !important; color: #f56c6c; }
.f-busy { border-color: #e6a23c !important; color: #e6a23c; }
.f-free { border-color: #67c23a !important; }
.factor-tip { font-size: 12px; color: var(--el-text-color-secondary); margin: 6px 0; }
</style>
