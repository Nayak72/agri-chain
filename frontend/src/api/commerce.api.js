import { listRecords } from './pagination'
import apiClient from './client'

export const ordersApi = {
  list: (params) => listRecords('/purchase-orders', params),
  get: (id) => apiClient.get(`/purchase-orders/${id}`),
  create: (data) => apiClient.post('/purchase-orders', data),
  accept: (id) => apiClient.post(`/purchase-orders/${id}/accept`),
  reject: (id) => apiClient.post(`/purchase-orders/${id}/reject`),
  cancel: (id) => apiClient.post(`/purchase-orders/${id}/cancel`),
}

export const freightBookingsApi = {
  cancel: id => apiClient.post(`/freight-bookings/${id}/cancel`),
  list: (params) => listRecords('/freight-bookings', params),
  get: (id) => apiClient.get(`/freight-bookings/${id}`),
  create: (data) => apiClient.post('/freight-bookings', data),
  update: (id, data) => apiClient.patch(`/freight-bookings/${id}`, data),
}

export const freightQuotesApi = {
  list: (params) => listRecords('/freight-quotes', params),
  get: (id) => apiClient.get(`/freight-quotes/${id}`),
  create: (data) => apiClient.post('/freight-quotes', data),
  accept: (id) => apiClient.post(`/freight-quotes/${id}/accept`),
}

export const transportersApi = {
  list: (params) => listRecords('/transporters', params),
  get: (id) => apiClient.get(`/transporters/${id}`),
  create: (data) => apiClient.post('/transporters', data),
  approve: (id) => apiClient.post(`/transporters/${id}/approve`),
}

export const fleetApi = {
  listVehicles: (params) => listRecords('/vehicles', params),
  getVehicle: (id) => apiClient.get(`/vehicles/${id}`),
  createVehicle: (data) => apiClient.post('/vehicles', data),
  updateVehicle: (id, data) => apiClient.patch(`/vehicles/${id}`, data),
}

export const driversApi = {
  linkUser: (id, userId) => apiClient.post(`/drivers/${id}/link-user`, { user_id: userId }),
  list: (params) => listRecords('/drivers', params),
  get: (id) => apiClient.get(`/drivers/${id}`),
  create: (data) => apiClient.post('/drivers', data),
  update: (id, data) => apiClient.patch(`/drivers/${id}`, data),
}

export const shipmentsApi = {
  list: (params) => listRecords('/shipments', params),
  get: (id) => apiClient.get(`/shipments/${id}`),
  create: (data) => apiClient.post('/shipments', data),
  timeline: (id) => apiClient.get(`/shipments/${id}/timeline`),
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
  list: (params) => listRecords('/checkpoints', params),
  get: (id) => apiClient.get(`/checkpoints/${id}`),
  create: (data) => apiClient.post('/checkpoints', data),
}


