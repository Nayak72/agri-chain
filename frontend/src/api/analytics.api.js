import apiClient from './client'

export const analyticsApi = {
  workspace: () => apiClient.get('/analytics/workspace'),
  dashboard: (config) =>
    apiClient.get('/analytics/dashboard', config),

  shipments: (params) =>
    apiClient.get('/analytics/shipments', { params }),

  fleet: (config) =>
    apiClient.get('/analytics/fleet', config),

  freight: (config) =>
    apiClient.get('/analytics/freight', config),

  quality: (config) =>
    apiClient.get('/analytics/quality', config),

  coldChain: (config) =>
    apiClient.get('/analytics/cold-chain', config),
}
