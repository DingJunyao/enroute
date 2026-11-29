/** 展示格式化工具 */

export function fmtDistance(m: number | null | undefined): string {
  if (m == null) return '—'
  if (m < 1000) return `${Math.round(m)} m`
  return `${(m / 1000).toFixed(1)} km`
}

export function fmtDuration(s: number | null | undefined): string {
  if (s == null) return '—'
  const m = Math.round(s / 60)
  if (m < 60) return `${m} 分钟`
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分`
}

export function fmtMoney(v: number | null | undefined, digits = 1): string {
  if (v == null) return '—'
  const sign = v < 0 ? '-' : ''
  return `${sign}¥${Math.abs(v).toFixed(digits)}`
}

export function fmtSigned(v: number | null | undefined, digits = 1): string {
  if (v == null) return '—'
  const sign = v > 0 ? '+' : ''
  return `${sign}${v.toFixed(digits)}`
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function fmtTimeHHMM(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function fmtLevel(metric: 'time' | 'distance' | 'cost', level: number): string {
  if (metric === 'time') return fmtDuration(level)
  if (metric === 'distance') return fmtDistance(level)
  return fmtMoney(level, 0)
}

export const POLICY_LABELS: Record<string, string> = {
  time: '时间优先',
  distance: '路程优先',
  cost: '成本优先',
}

export const MODE_LABELS: Record<string, string> = {
  exclusive: '独享',
  shared: '拼座',
}

export const TOLL_OPTION_LABELS: Record<string, string> = {
  driver_all: '司机全担',
  share_50: '对半分担',
  passenger_pays: '乘客承担',
}
