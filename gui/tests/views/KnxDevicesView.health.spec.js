import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

let knxprojApi
let knxHealthApi

const DEVICES = [
  { pa: '1.1.1', name: 'Kitchen Switch', manufacturer: 'Siemens', order_number: '5WG1', app_ref: 'APP', hierarchy_links: [] },
  { pa: '1.1.2', name: 'Dimmer', manufacturer: 'ABB', order_number: 'D1', app_ref: 'APP', hierarchy_links: [] },
  { pa: '1.1.3', name: 'Sensor', manufacturer: 'ABB', order_number: 'S1', app_ref: 'APP', hierarchy_links: [] },
]

beforeEach(() => {
  vi.resetModules()
  knxprojApi = {
    listDevices: vi.fn().mockResolvedValue({ data: { items: DEVICES, total: 3, page: 0, size: 25, pages: 1 } }),
    getDevice: vi.fn().mockResolvedValue({ data: { ...DEVICES[0], comm_objects: [] } }),
    setDeviceHierarchyLinks: vi.fn(),
  }
  knxHealthApi = {
    listDevices: vi.fn().mockResolvedValue({
      data: {
        items: [
          { individual_address: '1.1.1', passive_state: 'seen', last_seen_at: '2026-12-20T10:00:00+00:00', monitoring: { enabled: true, method: 'pa_check' }, check: { state: 'reachable' } },
          { individual_address: '1.1.2', passive_state: 'stale', last_seen_at: null, monitoring: { enabled: false, method: 'none' }, check: { state: 'unreachable' } },
          { individual_address: '1.1.3', passive_state: 'unknown', last_seen_at: null, monitoring: { enabled: false, method: 'none' }, check: { state: 'unknown' } },
        ],
        unknown_sources: 2,
      },
    }),
    getDevice: vi.fn().mockResolvedValue({ data: { individual_address: '1.1.1', passive_state: 'seen', stale_after_s: 86400, observations: [], monitoring: { method: 'none', enabled: false }, check: { state: 'unknown' }, events: [] } }),
    instances: vi.fn().mockResolvedValue({ data: [] }),
  }
  vi.doMock('@/api/client', () => ({ knxprojApi, knxHealthApi, hierarchyApi: { listTrees: vi.fn().mockResolvedValue({ data: [] }) } }))
})

afterEach(() => {
  vi.doUnmock('@/api/client')
})

async function mountView({ admin = true } = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const { useAuthStore } = await import('@/stores/auth')
  useAuthStore().user = { id: 'u1', username: 'x', is_admin: admin }
  const { default: View } = await import('@/views/KnxDevicesView.vue')
  const wrapper = mount(View, {
    global: {
      plugins: [pinia],
      stubs: {
        RouterLink: { props: ['to'], template: '<a :data-to="JSON.stringify(to)"><slot /></a>' },
        HierarchyCombobox: { template: '<div />' },
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('KnxDevicesView — device health (#1474)', () => {
  it('shows passive and active state per device', async () => {
    const wrapper = await mountView()
    const first = wrapper.find('[data-testid="knx-device-health-1.1.1"]').text()
    expect(first).toContain('Gesehen')
    expect(first).toContain('Erreichbar')
    expect(wrapper.find('[data-testid="knx-device-health-1.1.2"]').text()).toContain('Nicht erreichbar')
    // Never checked and not monitored: no active badge.
    expect(wrapper.find('[data-testid="knx-device-health-1.1.3"]').text()).toBe('Nicht beobachtet')
  })

  it('hints at unknown source addresses for admins', async () => {
    const wrapper = await mountView()
    const hint = wrapper.find('[data-testid="knx-devices-unknown-sources"]')
    expect(hint.text()).toContain('2 physikalische Adressen')
    expect(hint.find('a').attributes('data-to')).toContain('KnxDiagnostics')
  })

  it('shows no hint to non-admins', async () => {
    const wrapper = await mountView({ admin: false })
    expect(wrapper.find('[data-testid="knx-devices-unknown-sources"]').exists()).toBe(false)
  })

  it('keeps the list when health cannot be loaded', async () => {
    knxHealthApi.listDevices.mockRejectedValue(new Error('503'))
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-device-row-1.1.1"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-device-health-1.1.1"]').text()).toBe('—')
  })

  it('tolerates an empty health response', async () => {
    knxHealthApi.listDevices.mockResolvedValue({ data: {} })
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-device-health-1.1.1"]').text()).toBe('—')
  })

  it('reloads health with the list and after a panel update', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-testid="knx-devices-refresh"]').trigger('click')
    await flushPromises()
    expect(knxHealthApi.listDevices).toHaveBeenCalledTimes(2)
    await wrapper.find('[data-testid="knx-device-row-1.1.1"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-health-panel"]').exists()).toBe(true)
    wrapper.findComponent({ name: 'KnxDeviceHealthPanel' }).vm.$emit('updated', '1.1.1')
    await flushPromises()
    expect(knxHealthApi.listDevices).toHaveBeenCalledTimes(3)
  })
})
