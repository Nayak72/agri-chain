import { listRecords } from './pagination'
import apiClient from './client'

export const farmsApi = {
  list: (params) => listRecords('/farms', params),
  get: (id) => apiClient.get(`/farms/${id}`),
  create: (data) => apiClient.post('/farms', data),
  update: (id, data) => apiClient.patch(`/farms/${id}`, data),
}

export const produceApi = {
  list: (params) => listRecords('/produce', params),
  get: (id) => apiClient.get(`/produce/${id}`),
  create: (data) => apiClient.post('/produce', data),
  update: (id, data) => apiClient.patch(`/produce/${id}`, data),
}

export const batchesApi = {
  list: (params) => listRecords('/batches', params),
  get: (id) => apiClient.get(`/batches/${id}`),
  create: (data) => apiClient.post('/batches', data),
  update: (id, data) => apiClient.patch(`/batches/${id}`, data),
}

export const warehousesApi = {
  list: (params) => listRecords('/warehouses', params),
  get: (id) => apiClient.get(`/warehouses/${id}`),
  create: (data) => apiClient.post('/warehouses', data),
  update: (id, data) => apiClient.patch(`/warehouses/${id}`, data),
}

export const inventoryApi = {
  list: (params) => listRecords('/inventory', params),
  receipts: (params) => listRecords('/inventory/receipts', params),
  createReceipt: (warehouseId, data) => apiClient.post(`/inventory/warehouses/${warehouseId}/receipts`, data),
}

