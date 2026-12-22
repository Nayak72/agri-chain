import { apiClient, authClient, sessionClient } from './client'

export const authApi = {
  login: (email, password, signal) => authClient.post('/auth/login', { email, password }, { signal }),
  register: (data, signal) => authClient.post('/auth/register', data, { signal }),
  renew: (sid, refresh, signal) =>
    sessionClient.post(`/auth/sessions/${sid}/${refresh ? 'refresh' : 'restore'}`, null, { signal }),
  logout: (sid, token) => sessionClient.delete(`/auth/sessions/${sid}`, {
    withCredentials: true,
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  }),
  me: () => apiClient.get('/auth/me'),
  activity: () => apiClient.post('/auth/activity'),
  logoutEverywhere: () => apiClient.post('/auth/logout-everywhere', null, { withCredentials: true }),
  changePassword: (currentPassword, newPassword) =>
    apiClient.post('/auth/change-password', { current_password: currentPassword, new_password: newPassword }, { withCredentials: true }),
}
