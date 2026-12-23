import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

let api

beforeEach(() => {
  vi.resetModules()
  api = Object.assign(vi.fn().mockResolvedValue({ data: {} }), {
    interceptors: {
      request: { use: vi.fn() },
      response: { use: vi.fn() },
    },
    get: vi.fn().mockResolvedValue({ data: [] }),
    post: vi.fn().mockResolvedValue({ data: {} }),
    patch: vi.fn().mockResolvedValue({ data: {} }),
    put: vi.fn().mockResolvedValue({ data: {} }),
    delete: vi.fn().mockResolvedValue({ data: {} }),
  })
  vi.doMock('axios', () => ({ default: { create: vi.fn(() => api), get: vi.fn(), post: vi.fn() } }))
})

afterEach(() => {
  vi.doUnmock('axios')
})

describe('adapterApi connection test', () => {
  it('sends the unit ID of a connection test, or none', async () => {
    const { adapterApi } = await import('@/api/client')

    await adapterApi.testInstance('mb-1', { host: 'plc' })
    await adapterApi.testInstance('mb-1', { host: 'plc' }, 7)

    const url = '/adapters/instances/mb-1/test'
    expect(api.post).toHaveBeenNthCalledWith(1, url, { config: { host: 'plc' }, unit_id: null }, { timeout: 60000 })
    expect(api.post).toHaveBeenNthCalledWith(2, url, { config: { host: 'plc' }, unit_id: 7 }, { timeout: 60000 })
  })

  it('scans a block of unit IDs with an abort signal', async () => {
    const { adapterApi } = await import('@/api/client')
    const { signal } = new AbortController()

    await adapterApi.scanModbusUnits('mb-1', { host: 'plc' }, 1, 8, signal)

    expect(api.post).toHaveBeenCalledWith(
      '/adapters/instances/mb-1/test',
      { config: { host: 'plc' }, unit_scan: { first: 1, last: 8 } },
      { timeout: 60000, signal },
    )
  })
})
