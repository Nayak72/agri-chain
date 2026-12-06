import { listRecords } from './pagination'
import apiClient from './client'

const SIMULATOR_READ_TIMEOUT_MS = 20_000
const SIMULATOR_MUTATION_TIMEOUT_MS = 25_000

export const sensorsApi = {
  capabilities: (config = {}) =>
    apiClient.get('/sensors/capabilities', {
      timeout: SIMULATOR_READ_TIMEOUT_MS,
      ...config,
    }),
  nextReading: (shipmentId, scenario = 'NORMAL', sessionId = null, config = {}, operationId = crypto.randomUUID()) =>
    apiClient.post(
      `/sensors/shipments/${shipmentId}/simulation/next-reading`,
      { scenario, session_id: sessionId, operation_id: operationId },
      { timeout: SIMULATOR_MUTATION_TIMEOUT_MS, ...config }
    ),
  sessions: (shipmentId, config = {}) =>
    apiClient.get(`/sensors/shipments/${shipmentId}/simulation/sessions`, {
      timeout: SIMULATOR_READ_TIMEOUT_MS,
      ...config,
    }),
  startSession: (shipmentId, data, config = {}) =>
    apiClient.post(
      `/sensors/shipments/${shipmentId}/simulation/sessions`,
      data,
      { timeout: SIMULATOR_MUTATION_TIMEOUT_MS, ...config }
    ),
  controlSession: (shipmentId, sessionId, action, config = {}) =>
    apiClient.post(
      `/sensors/shipments/${shipmentId}/simulation/sessions/${sessionId}/${action}`,
      undefined,
      { timeout: SIMULATOR_MUTATION_TIMEOUT_MS, ...config }
    ),
  readings: (shipmentId, params, config = {}) =>
    apiClient.get(`/sensors/shipments/${shipmentId}/sensor-readings`, {
      timeout: SIMULATOR_READ_TIMEOUT_MS,
      ...config,
      params,
    }),
  alerts: (shipmentId, params, config = {}) =>
    apiClient.get(`/sensors/shipments/${shipmentId}/sensor-alerts`, {
      timeout: SIMULATOR_READ_TIMEOUT_MS,
      ...config,
      params,
    }),
  acknowledgeAlert: (alertId, config = {}) =>
    apiClient.post(
      `/sensors/sensor-alerts/${alertId}/acknowledge`,
      undefined,
      { timeout: SIMULATOR_MUTATION_TIMEOUT_MS, ...config }
    ),
  resolveAlert: (alertId, data = {}, config = {}) =>
    apiClient.post(
      `/sensors/sensor-alerts/${alertId}/resolve`,
      data,
      { timeout: SIMULATOR_MUTATION_TIMEOUT_MS, ...config }
    ),
}

export const deliveryApi = {
  reports: (params, config) => listRecords('/delivery/reports', params, config),
  getReport: (shipmentId, config) =>
    apiClient.get(`/delivery/shipments/${shipmentId}/delivery-report`, config),
  getReportById: (reportId, config) =>
    apiClient.get(`/delivery/reports/${reportId}`, config),
  confirmDelivery: (shipmentId, data) =>
    apiClient.post(`/delivery/shipments/${shipmentId}/confirm-delivery`, data),
  rejectDelivery: (shipmentId, data) =>
    apiClient.post(`/delivery/shipments/${shipmentId}/reject-delivery`, data),
}

export const ledgerApi = {
  blocks: (params, config) => listRecords('/ledger/blocks', params, config),
  verify: (config) => apiClient.get('/ledger/verify', config),
  entityHistory: (entityType, entityId, config) =>
    apiClient.get(`/ledger/entities/${entityType}/${entityId}`, config),
}
