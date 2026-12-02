import { listRecords } from './pagination'
import apiClient from './client'

export const ordersApi = {
  list: (params, config) => listRecords('/purchase-orders', params, config),
  get: (id, config) => apiClient.get(`/purchase-orders/${id}`, config),
  create: (data) => apiClient.post('/purchase-orders', data),
  accept: (id) => apiClient.post(`/purchase-orders/${id}/accept`),
  reject: (id) => apiClient.post(`/purchase-orders/${id}/reject`),
  cancel: (id) => apiClient.post(`/purchase-orders/${id}/cancel`),
}

export const freightBookingsApi = {
  cancel: (id) => apiClient.post(`/freight-bookings/${id}/cancel`),
  list: (params, config) => listRecords('/freight-bookings', params, config),
  get: (id, config) => apiClient.get(`/freight-bookings/${id}`, config),
  create: (data) => apiClient.post('/freight-bookings', data),
  update: (id, data) => apiClient.patch(`/freight-bookings/${id}`, data),
}

export const freightQuotesApi = {
  list: (params, config) => listRecords('/freight-quotes', params, config),
  get: (id, config) => apiClient.get(`/freight-quotes/${id}`, config),
  create: (data) => apiClient.post('/freight-quotes', data),
  accept: (id) => apiClient.post(`/freight-quotes/${id}/accept`),
}

export const transportersApi = {
  list: (params, config) => listRecords('/transporters', params, config),
  get: (id, config) => apiClient.get(`/transporters/${id}`, config),
  create: (data) => apiClient.post('/transporters', data),
  approve: (id) => apiClient.post(`/transporters/${id}/approve`),
}

export const fleetApi = {
  listVehicles: (params, config) => listRecords('/vehicles', params, config),
  getVehicle: (id, config) => apiClient.get(`/vehicles/${id}`, config),
  createVehicle: (data) => apiClient.post('/vehicles', data),
  updateVehicle: (id, data) => apiClient.patch(`/vehicles/${id}`, data),
}

export const driversApi = {
  linkUser: (id, userId) => apiClient.post(`/drivers/${id}/link-user`, { user_id: userId }),
  list: (params, config) => listRecords('/drivers', params, config),
  get: (id, config) => apiClient.get(`/drivers/${id}`, config),
  create: (data) => apiClient.post('/drivers', data),
  update: (id, data) => apiClient.patch(`/drivers/${id}`, data),
}

export const shipmentsApi = {
  list: (params, config) => listRecords('/shipments', params, config),
  get: (id, config) => apiClient.get(`/shipments/${id}`, config),
  create: (data) => apiClient.post('/shipments', data),
  timeline: (id, config) => apiClient.get(`/shipments/${id}/timeline`, config),
  assignVehicle: (id, vehicleId) => apiClient.post(`/shipments/${id}/assign-vehicle`, { vehicle_id: vehicleId }),
  assignDriver: (id, driverId) => apiClient.post(`/shipments/${id}/assign-driver`, { driver_id: driverId }),
  load: (id, data) => apiClient.post(`/shipments/${id}/load`, data),
  dispatch: (id) => apiClient.post(`/shipments/${id}/dispatch`),
  startTransit: (id) => apiClient.post(`/shipments/${id}/start-transit`),
  arrive: (id) => apiClient.post(`/shipments/${id}/arrive`),
  outForDelivery: (id) => apiClient.post(`/shipments/${id}/out-for-delivery`),
  cancel: (id, reason) => apiClient.post(`/shipments/${id}/cancel`, { reason }),
  receiveReturn: (id, data) => apiClient.post(`/shipments/${id}/return-receipt`, data),
  receivePartialReturn: (id, data) => apiClient.post(`/shipments/${id}/partial-return`, data),
}

export const checkpointsApi = {
  list: (params, config) => listRecords('/checkpoints', params, config),
  get: (id, config) => apiClient.get(`/checkpoints/${id}`, config),
  create: (data) => apiClient.post('/checkpoints', data),
}
