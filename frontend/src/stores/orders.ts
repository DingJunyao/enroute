import { defineStore } from 'pinia'
import { createOrder, deleteOrder, listOrders, updateOrder } from '../api'
import type { RideOrder } from '../types'

export const useOrdersStore = defineStore('orders', {
  state: () => ({ items: [] as RideOrder[], loaded: false }),
  actions: {
    async fetch() {
      this.items = await listOrders()
      this.loaded = true
    },
    async create(data: Partial<RideOrder>) {
      await createOrder(data)
      await this.fetch()
    },
    async update(id: number, data: Partial<RideOrder>) {
      await updateOrder(id, data)
      await this.fetch()
    },
    async remove(id: number) {
      await deleteOrder(id)
      await this.fetch()
    },
  },
})
