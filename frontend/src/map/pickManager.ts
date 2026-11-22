/** 全局地图点选管理：一次只允许一个活跃的点选请求。 */
type PickCb = (lng: number, lat: number) => void

let activeCb: PickCb | null = null
const listeners = new Set<() => void>()

function notify() {
  listeners.forEach((fn) => fn())
}

export function requestPick(cb: PickCb) {
  activeCb = cb
  notify()
}

export function dispatchPick(lng: number, lat: number) {
  if (!activeCb) return
  const cb = activeCb
  activeCb = null
  notify()
  cb(lng, lat)
}

export function cancelPick() {
  if (activeCb) {
    activeCb = null
    notify()
  }
}

export function onPickStateChange(fn: () => void) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function isPicking(): boolean {
  return activeCb !== null
}
