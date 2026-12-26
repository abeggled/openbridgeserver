/** Telemetry endpoints in the API client (#1238). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

let api

beforeEach(() => {
  vi.resetModules()
  api = Object.assign(vi.fn(), {
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    get: vi.fn().mockResolvedValue({ data: {} }),
    post: vi.fn().mockResolvedValue({ data: {} }),
    put: vi.fn().mockResolvedValue({ data: {} }),
  })
  vi.doMock('axios', () => ({ default: { create: vi.fn(() => api), get: vi.fn(), post: vi.fn() } }))
})

afterEach(() => vi.doUnmock('axios'))

describe('telemetryApi', () => {
  it('maps every call to its endpoint', async () => {
    const { telemetryApi } = await import('@/api/client')
    await telemetryApi.status()
    await telemetryApi.preview(true)
    await telemetryApi.saveConsent(true, false)
    await telemetryApi.resetId()
    await telemetryApi.promptSeen()

    expect(api.get.mock.calls).toEqual([['/system/telemetry'], ['/system/telemetry/preview', { params: { features: true } }]])
    expect(api.put).toHaveBeenCalledWith('/system/telemetry', { basic_consent: true, features_consent: false })
    expect(api.post.mock.calls).toEqual([['/system/telemetry/reset-id'], ['/system/telemetry/prompt-seen']])
  })
})
