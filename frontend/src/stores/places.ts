import { defineStore } from 'pinia'
import { createPlace, deletePlace, listPlaces, updatePlace } from '../api'
import type { Place } from '../types'

export const usePlacesStore = defineStore('places', {
  state: () => ({ items: [] as Place[], loaded: false }),
  getters: {
    located: (s) => s.items.filter((p) => p.lng != null && p.lat != null),
  },
  actions: {
    async fetch() {
      this.items = await listPlaces()
      this.loaded = true
    },
    async create(data: Partial<Place>) {
      await createPlace(data)
      await this.fetch()
    },
    async update(id: number, data: Partial<Place>) {
      await updatePlace(id, data)
      await this.fetch()
    },
    async remove(id: number) {
      await deletePlace(id)
      await this.fetch()
    },
  },
})
