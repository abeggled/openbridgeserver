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

describe('adapterApi HTTP_API sharing routes (#1617)', () => {
  it('calls the profile and object routes of one instance', async () => {
    const { adapterApi } = await import('@/api/client')

    await adapterApi.httpApiExportProfile('i-1')
    await adapterApi.httpApiProfilePreview('i-1', { profile: {} })
    await adapterApi.httpApiApplyProfile('i-1', { profile: {}, objects: [] })
    await adapterApi.httpApiObjectsPreview('i-1')
    await adapterApi.httpApiObjectsPreview('i-1', { objects: ['a'] })
    await adapterApi.httpApiCreateObjects('i-1', { objects: ['a'] })

    expect(api.get).toHaveBeenCalledWith('/adapters/instances/i-1/http-api/profile')
    expect(api.post.mock.calls).toEqual([
      ['/adapters/instances/i-1/http-api/profile-preview', { profile: {} }],
      ['/adapters/instances/i-1/http-api/profile', { profile: {}, objects: [] }],
      ['/adapters/instances/i-1/http-api/objects-preview', {}],
      ['/adapters/instances/i-1/http-api/objects-preview', { objects: ['a'] }],
      ['/adapters/instances/i-1/http-api/objects', { objects: ['a'] }],
    ])
  })
})

describe('adapterApi HTTP_API catalog routes (#1627)', () => {
  it('calls the catalog, entry, test data and settings routes', async () => {
    const { adapterApi } = await import('@/api/client')

    await adapterApi.httpApiFixtures('i-1')
    await adapterApi.httpApiCatalog('i-1')
    await adapterApi.httpApiCatalog('i-1', true)
    await adapterApi.httpApiCatalogEntry('i-1', 'my-pv/ac-thor-9s')
    await adapterApi.httpApiCatalogSettings()
    await adapterApi.httpApiSaveCatalogSettings({ enabled: false, url: 'https://x/index.json' })

    expect(api.get.mock.calls).toEqual([
      ['/adapters/instances/i-1/http-api/fixtures'],
      ['/adapters/instances/i-1/http-api/catalog', { params: {} }],
      ['/adapters/instances/i-1/http-api/catalog', { params: { refresh: true } }],
      ['/adapters/instances/i-1/http-api/catalog-entry', { params: { id: 'my-pv/ac-thor-9s' } }],
      ['/adapters/http-api/catalog-settings'],
    ])
    expect(api.put).toHaveBeenCalledWith('/adapters/http-api/catalog-settings', { enabled: false, url: 'https://x/index.json' })
  })
})

describe('adapterApi HTTP_API catalog of the instance form (#1627)', () => {
  it('calls the routes without an instance', async () => {
    const { adapterApi } = await import('@/api/client')

    await adapterApi.httpApiGlobalCatalog()
    await adapterApi.httpApiGlobalCatalog(true)
    await adapterApi.httpApiGlobalCatalogEntry('my-pv/ac-thor-9s')

    expect(api.get.mock.calls).toEqual([
      ['/adapters/http-api/catalog', { params: {} }],
      ['/adapters/http-api/catalog', { params: { refresh: true } }],
      ['/adapters/http-api/catalog-entry', { params: { id: 'my-pv/ac-thor-9s' } }],
    ])
  })
})
