// #1617: an HTTP_API binding whose capability the instance's profile lacks is marked.
import { mount, flushPromises } from '@vue/test-utils'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import DataPointDetailView from '@/views/DataPointDetailView.vue'

const apiMocks = vi.hoisted(() => ({
  dpApi: { get: vi.fn(), listBindings: vi.fn(), knxContext: vi.fn(), writeValue: vi.fn() },
  logicApi: { datapointUsages: vi.fn() },
  adapterApi: { getInstance: vi.fn() },
  systemApi: { datatypes: vi.fn() },
  knxprojApi: { listGA: vi.fn() },
  knxHealthApi: { groupAddresses: vi.fn(), instances: vi.fn(), setGaMonitoring: vi.fn(), checkGa: vi.fn() },
}))
const authState = vi.hoisted(() => ({ isAdmin: true }))

vi.mock('@/api/client', () => apiMocks)
vi.mock('@/stores/auth', () => ({ useAuthStore: () => authState }))

const STUBS = {
  RouterLink: { template: '<a><slot /></a>' },
  DataPointHierarchyCard: { template: '<div />' },
  DataPointForm: { template: '<div />' },
  BindingForm: { template: '<div />' },
  Modal: { template: '<div />' },
  ConfirmDialog: { template: '<div />' },
}

beforeEach(() => {
  vi.clearAllMocks()
  apiMocks.systemApi.datatypes.mockResolvedValue({ data: [{ name: 'FLOAT' }] })
  apiMocks.dpApi.get.mockResolvedValue({
    data: { id: 'dp-1', name: 'Leistung', data_type: 'FLOAT', unit: 'W', tags: [], mqtt_topic: 'dp/dp-1/value', value: null, quality: 'uncertain' },
  })
  apiMocks.dpApi.listBindings.mockResolvedValue({
    data: [
      { id: 'b-1', enabled: true, direction: 'SOURCE', adapter_type: 'HTTP_API', adapter_instance_id: 'inst-1', config: { capability: 'power' } },
      { id: 'b-2', enabled: true, direction: 'DEST', adapter_type: 'HTTP_API', adapter_instance_id: 'inst-1', config: { capability: 'switch' } },
      { id: 'b-3', enabled: true, direction: 'SOURCE', adapter_type: 'HTTP_API', adapter_instance_id: 'inst-2', config: { capability: 'gone' } },
      { id: 'b-4', enabled: true, direction: 'SOURCE', adapter_type: 'HTTP_API', adapter_instance_id: 'inst-3', config: {} },
      { id: 'b-5', enabled: true, direction: 'SOURCE', adapter_type: 'HTTP_API', adapter_instance_id: null, config: { capability: 'x' } },
      { id: 'b-6', enabled: true, direction: 'SOURCE', adapter_type: 'MQTT', adapter_instance_id: 'inst-9', config: { topic: 'x' } },
    ],
  })
  apiMocks.adapterApi.getInstance.mockImplementation(async (id) => {
    if (id === 'inst-2') throw new Error('forbidden')
    if (id === 'inst-3') return { data: { config: {} } }
    return { data: { config: { profile: { capabilities: { power: {} } } } } }
  })
  apiMocks.logicApi.datapointUsages.mockResolvedValue({ data: [] })
  apiMocks.knxprojApi.listGA.mockResolvedValue({ data: { total: 0, items: [], group_address_style: 'ThreeLevel' } })
})

describe('DataPointDetailView HTTP_API capability marker (#1617)', () => {
  it('marks only the binding whose capability is gone from a readable profile', async () => {
    const wrapper = mount(DataPointDetailView, { props: { id: 'dp-1' }, global: { stubs: STUBS } })
    await flushPromises()
    expect(apiMocks.adapterApi.getInstance.mock.calls.map(([id]) => id).sort()).toEqual(['inst-1', 'inst-2', 'inst-3'])
    const markers = wrapper.findAll('[data-testid="binding-capability-missing"]')
    expect(markers).toHaveLength(1)
    expect(markers[0].text()).toBe('Fähigkeit fehlt')
    expect(markers[0].attributes('title')).toContain('„switch“')
  })
})
