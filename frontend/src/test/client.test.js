import { describe, it, expect } from 'vitest'
import { apiClient, tokenStore } from '../api/client.js'

describe('tokenStore', () => {
  it('stores and retrieves a token', () => {
    tokenStore.set('test-token-abc')
    expect(tokenStore.get()).toBe('test-token-abc')
  })
  it('clears the token', () => {
    tokenStore.set('some-token')
    tokenStore.clear()
    expect(tokenStore.get()).toBeNull()
  })
})

it('rejects successful delayed responses from a previous account', async () => {
  tokenStore.set('farmer')
  const config = { authGeneration: tokenStore.generation() }
  tokenStore.set('buyer')
  expect(() => apiClient.interceptors.response.handlers[0].fulfilled({ config }))
    .toThrow('Session changed')
  expect(tokenStore.get()).toBe('buyer')
  tokenStore.clear()
})
