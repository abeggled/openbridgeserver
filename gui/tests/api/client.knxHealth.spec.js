// #1474: KNX health client — devices by physical address in the path, group addresses never in the path.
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
    put: vi.fn().mockResolvedValue({ data: {} }),
  })
  vi.doMock('axios', () => ({ default: { create: vi.fn(() => api), get: vi.fn(), post: vi.fn() } }))
})

afterEach(() => {
  vi.doUnmock('axios')
})

describe('knxHealthApi', () => {
  it('addresses devices, instances and events', async () => {
    const { knxHealthApi } = await import('@/api/client')

    await knxHealthApi.listDevices()
    await knxHealthApi.getDevice('1.1.5')
    await knxHealthApi.setMonitoring('1.1.5', { method: 'pa_check' })
    await knxHealthApi.check('1.1.5')
    await knxHealthApi.unknownSources()
    await knxHealthApi.instances()
    await knxHealthApi.history('inst/1', 60)
    await knxHealthApi.setSettings('inst/1', { maintenance: true })
    await knxHealthApi.events()
    await knxHealthApi.events({ limit: 5 })

    expect(api.get).toHaveBeenCalledWith('/knx/health/devices')
    expect(api.get).toHaveBeenCalledWith('/knx/health/devices/1.1.5')
    expect(api.put).toHaveBeenCalledWith('/knx/health/devices/1.1.5/monitoring', { method: 'pa_check' })
    expect(api.post).toHaveBeenCalledWith('/knx/health/devices/1.1.5/check', {}, { timeout: 60_000 })
    expect(api.get).toHaveBeenCalledWith('/knx/health/unknown-sources')
    expect(api.get).toHaveBeenCalledWith('/knx/health/instances')
    expect(api.get).toHaveBeenCalledWith('/knx/health/instances/inst%2F1/history', { params: { minutes: 60 } })
    expect(api.put).toHaveBeenCalledWith('/knx/health/instances/inst%2F1/settings', { maintenance: true })
    expect(api.get).toHaveBeenCalledWith('/knx/health/events', { params: {} })
    expect(api.get).toHaveBeenCalledWith('/knx/health/events', { params: { limit: 5 } })
  })

  it('sends group addresses as a repeated query parameter and in the body', async () => {
    const { knxHealthApi } = await import('@/api/client')

    await knxHealthApi.groupAddresses()
    await knxHealthApi.groupAddresses(['1/2/3', '1/2/4'])
    await knxHealthApi.setGaMonitoring({ group_address: '1/2/3', method: 'ga_read' })
    await knxHealthApi.checkGa('1/2/3')

    const serializer = { paramsSerializer: { indexes: null } }
    expect(api.get).toHaveBeenNthCalledWith(1, '/knx/health/group-addresses', { params: { ga: [] }, ...serializer })
    expect(api.get).toHaveBeenNthCalledWith(2, '/knx/health/group-addresses', { params: { ga: ['1/2/3', '1/2/4'] }, ...serializer })
    expect(api.put).toHaveBeenCalledWith('/knx/health/group-addresses/monitoring', { group_address: '1/2/3', method: 'ga_read' })
    expect(api.post).toHaveBeenCalledWith('/knx/health/group-addresses/check', { group_address: '1/2/3' }, { timeout: 60_000 })
  })
})
