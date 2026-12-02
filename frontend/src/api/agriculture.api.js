import { listRecords } from './pagination'
import apiClient from './client'

export const farmsApi = {
  list: (params, config) => listRecords('/farms', params, config),
  get: (id, config) => apiClient.get(`/farms/${id}`, config),
  create: (data) => apiClient.post('/farms', data),
  update: (id, data) => apiClient.patch(`/farms/${id}`, data),
}

export const produceApi = {
  list: (params, config) => listRecords('/produce', params, config),
  get: (id, config) => apiClient.get(`/produce/${id}`, config),
  create: (data) => apiClient.post('/produce', data),
  update: (id, data) => apiClient.patch(`/produce/${id}`, data),
}

export const batchesApi = {
  list: (params, config) => listRecords('/batches', params, config),
  get: (id, config) => apiClient.get(`/batches/${id}`, config),
  create: (data) => apiClient.post('/batches', data),
  update: (id, data) => apiClient.patch(`/batches/${id}`, data),
}

export const warehousesApi = {
  list: (params, config) => listRecords('/warehouses', params, config),
  get: (id, config) => apiClient.get(`/warehouses/${id}`, config),
  create: (data) => apiClient.post('/warehouses', data),
  update: (id, data) => apiClient.patch(`/warehouses/${id}`, data),
}

export const inventoryApi = {
  list: (params, config) => listRecords('/inventory', params, config),
  receipts: (params, config) => listRecords('/inventory/receipts', params, config),
  createReceipt: (warehouseId, data) => apiClient.post(`/inventory/warehouses/${warehouseId}/receipts`, data),
}
