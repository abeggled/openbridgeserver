// #1474: the KNX binding of a datapoint shows the health of its group addresses (admin-only, like the API).
import { mount, flushPromises } from '@vue/test-utils'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import DataPointDetailView from '@/views/DataPointDetailView.vue'

const apiMocks = vi.hoisted(() => ({
  dpApi: { get: vi.fn(), listBindings: vi.fn(), knxContext: vi.fn(), writeValue: vi.fn() },
  logicApi: { datapointUsages: vi.fn() },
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

function gaHealth(address, state) {
  return {
    group_address: address,
    name: '',
    datapoints: [],
    monitoring: { method: 'ga_passive', enabled: true, adapter_instance_id: null, interval_s: 3600, timeout_s: 3, fail_threshold: 3, recover_threshold: 2, passive_window_s: 3600, expected_source: null },
    check: { state, alarm_active: false, last_checked_at: null, last_error_code: null, last_error_params: {} },
    last_seen_at: null,
    last_source: null,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  authState.isAdmin = true
  apiMocks.systemApi.datatypes.mockResolvedValue({ data: [{ name: 'BOOLEAN' }] })
  apiMocks.dpApi.get.mockResolvedValue({
    data: { id: 'dp-1', name: 'Licht', data_type: 'BOOLEAN', unit: null, tags: [], mqtt_topic: 'dp/dp-1/value', value: null, quality: 'uncertain' },
  })
  apiMocks.dpApi.listBindings.mockResolvedValue({
    data: [
      { id: 'b-1', enabled: true, direction: 'BOTH', adapter_type: 'KNX', config: { group_address: '1/0/234', state_group_address: '1/0/235' } },
      { id: 'b-2', enabled: true, direction: 'SOURCE', adapter_type: 'knx', config: { group_address: '1/0/234' } },
      { id: 'b-3', enabled: true, direction: 'SOURCE', adapter_type: 'MQTT', config: { topic: 'x' } },
    ],
  })
  apiMocks.dpApi.knxContext.mockResolvedValue({ data: { datapoint_id: 'dp-1', group_addresses: [] } })
  apiMocks.logicApi.datapointUsages.mockResolvedValue({ data: [] })
  apiMocks.knxprojApi.listGA.mockResolvedValue({ data: { total: 0, items: [], group_address_style: 'ThreeLevel' } })
  apiMocks.knxHealthApi.groupAddresses.mockResolvedValue({ data: [gaHealth('1/0/234', 'reachable'), gaHealth('1/0/235', 'unreachable')] })
  apiMocks.knxHealthApi.instances.mockResolvedValue({ data: [{ adapter_instance_id: 'inst-1', name: 'KNX A' }] })
})

async function mountView() {
  const wrapper = mount(DataPointDetailView, { props: { id: 'dp-1' }, global: { stubs: STUBS } })
  await flushPromises()
  return wrapper
}

describe('DataPointDetailView group address health (#1474)', () => {
  it('loads the health of every bound group address once and shows it per address', async () => {
    const wrapper = await mountView()
    expect(apiMocks.knxHealthApi.groupAddresses).toHaveBeenCalledWith(['1/0/234', '1/0/235'])
    const states = wrapper.findAll('[data-testid="knx-ga-health-state"]').map((badge) => badge.text())
    // b-1 shows both addresses, b-2 its main address again.
    expect(states).toEqual(['Liefert Werte', 'Liefert keine Werte', 'Liefert Werte'])
  })

  it('reloads after a change of the monitoring', async () => {
    const wrapper = await mountView()
    apiMocks.knxHealthApi.groupAddresses.mockResolvedValue({ data: [gaHealth('1/0/234', 'suspect')] })
    wrapper.findComponent({ name: 'KnxGroupAddressHealth' }).vm.$emit('changed', '1/0/234')
    await flushPromises()
    expect(apiMocks.knxHealthApi.groupAddresses).toHaveBeenCalledTimes(2)
    expect(wrapper.findAll('[data-testid="knx-ga-health-state"]').map((badge) => badge.text())).toEqual(['Verdächtig', 'Verdächtig'])
  })

  it('is not shown to non-admins', async () => {
    authState.isAdmin = false
    const wrapper = await mountView()
    expect(apiMocks.knxHealthApi.groupAddresses).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="knx-ga-health"]').exists()).toBe(false)
  })

  it('asks nothing without KNX group addresses', async () => {
    apiMocks.dpApi.listBindings.mockResolvedValue({ data: [{ id: 'b-3', enabled: true, direction: 'SOURCE', adapter_type: 'MQTT', config: {} }] })
    await mountView()
    expect(apiMocks.knxHealthApi.groupAddresses).not.toHaveBeenCalled()
  })

  it('stays usable when the health cannot be loaded', async () => {
    apiMocks.knxHealthApi.groupAddresses.mockRejectedValue(new Error('503'))
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-ga-health"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="datapoint-knx-ga"]')).toHaveLength(3)
  })
})
