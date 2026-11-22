import { defineStore } from 'pinia'
import { fetchConfig, saveConfig, saveSettings, testProvider } from '../api'
import type { AppConfig } from '../types'

export const useConfigStore = defineStore('config', {
  state: () => ({
    loaded: false,
    loading: false,
    data: null as AppConfig | null,
  }),
  getters: {
    defaults(state): AppConfig['defaults'] {
      return (
        state.data?.defaults ?? {
          routing_provider: 'auto',
          display_engine: 'leaflet',
          tile_source: 'amap',
          tianditu_tk: '',
          city: '',
        }
      )
    },
    settings(state): Record<string, any> {
      return state.data?.settings ?? {}
    },
    time_model(state) {
      return state.data?.time_model ?? null
    },
    effective(state) {
      return state.data?.effective ?? { routing_provider: null, is_demo: true }
    },
    providerViews(state): Record<string, any> {
      return state.data?.providers ?? {}
    },
  },
  actions: {
    async fetch() {
      this.loading = true
      try {
        this.data = await fetchConfig()
        this.loaded = true
      } finally {
        this.loading = false
      }
    },
    async saveConfig(patch: { providers?: any; defaults?: any }) {
      this.data = await saveConfig(patch)
    },
    async saveSettings(settings: Record<string, any>) {
      this.data = await saveSettings(settings)
    },
    async testProvider(pid: string) {
      return await testProvider(pid)
    },
  },
})
