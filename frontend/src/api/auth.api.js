import { apiClient, authClient } from './client'

export const authApi = {
  login: (email, password) =>
    authClient.post('/auth/login', { email, password }),

  register: (data) =>
    authClient.post('/auth/register', data),

  me: () =>
    apiClient.get('/auth/me'),

  logoutEverywhere: () =>
    apiClient.post('/auth/logout-everywhere', null, { withCredentials: true }),

  changePassword: (currentPassword, newPassword) =>
    apiClient.post('/auth/change-password', { current_password: currentPassword, new_password: newPassword }, { withCredentials: true }),
}
