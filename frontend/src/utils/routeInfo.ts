/** 路线耗时区间 / 轮渡等待 / 避让条件的展示文案。 */
import type { AvoidOptions, AvoidResult, AvoidSatisfied, RouteTiming } from '../types'
import { fmtDuration } from './format'

export type RouteLike = RouteTiming & { has_ferry?: boolean }

export const DEFAULT_AVOID: AvoidOptions = { tolls: false, ferry: false, highway: false }

export function avoidInfo(route: RouteLike): AvoidResult | null {
  const avoid = route.avoid
  if (!avoid || typeof avoid !== 'object' || !('requested' in avoid)) return null
  return avoid as AvoidResult
}

export function hasAvoidRequest(route: RouteLike): boolean {
  const avoid = avoidInfo(route)
  if (!avoid?.requested) return false
  return avoid.requested.tolls || avoid.requested.ferry || avoid.requested.highway
}

export function ferryTag(route: RouteLike): string | null {
  if (!route.has_ferry) return null
  const names = (route.ferry_names || []).join('、')
  const maxMin = Math.round((route.ferry_wait_max_s || 0) / 60)
  const wait = maxMin > 0 ? ` · 等待 0–${maxMin} 分` : ''
  return `${names ? `含轮渡 ${names}` : '含轮渡'}${wait}`
}

export function avoidTag(route: RouteLike): string | null {
  const avoid = avoidInfo(route)
  if (!avoid || !hasAvoidRequest(route)) return null
  if (avoid.supported === false) return '当前服务商不支持避让条件'
  const req = avoid.requested
  const sat = avoid.satisfied
  const names: Record<string, string> = { tolls: '收费', ferry: '轮渡', highway: '高速' }
  const failed: string[] = []
  const satisfied: string[] = []
  const keys: Array<keyof AvoidSatisfied> = ['tolls', 'ferry', 'highway']
  for (const key of keys) {
    if (!req[key]) continue
    if (sat[key]) satisfied.push(names[key])
    else failed.push(names[key])
  }
  if (failed.length) return `未避开${failed.join('/')}`
  return satisfied.length ? `已避开${satisfied.join('/')}` : null
}

export function tradeoffTag(route: RouteLike): string | null {
  const t = route.avoid_tradeoff
  if (!t) return null
  const minutes = Math.round((t.duration_s || 0) / 60)
  const cost = t.cost_yuan || 0
  if (minutes === 0 && Math.abs(cost) < 0.05) return null
  const signMin = minutes > 0 ? '+' : ''
  const signCost = cost > 0 ? '+' : ''
  return `避让代价 ${signMin}${minutes} 分 / ${signCost}${cost.toFixed(1)} 元`
}

export function candidateTag(route: RouteLike): string | null {
  const avoid = avoidInfo(route)
  if (!avoid) return null
  const count = avoid.candidate_count ?? avoid.candidates?.length ?? 0
  if (count <= 1) return null
  return `候选 ${count} 个`
}

/** 候选方案摘要，用于候选数量的悬浮提示。 */
export function candidateDetail(route: RouteLike): string {
  const avoid = avoidInfo(route)
  if (!avoid?.candidates?.length) return ''
  return avoid.candidates
    .map((item) => {
      const details = [item.label]
      if (item.has_ferry) details.push('含轮渡')
      if ((item.toll_yuan || 0) > 0) details.push(`路费¥${item.toll_yuan}`)
      return details.join('·')
    })
    .join('；')
}

export function durationText(route: RouteLike): string {
  const expected = route.duration_s || 0
  const max = route.duration_max_s || 0
  if (max > expected + 30) return `${fmtDuration(expected)}（最坏 ${fmtDuration(max)}）`
  return fmtDuration(expected)
}
