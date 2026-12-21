/**
 * Integrated help wiring on the KNX diagnostics view and the device health panel (#1474).
 * Every HelpButton points at a help_id documented in help/{de,en}/knxdevices/diagnostics.md.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const INSTANCE = {
  adapter_instance_id: 'a',
  name: 'KNX',
  connection_type: 'tunneling',
  running: true,
  connected: true,
  observer_installed: true,
  diagnosis_depth: 'cemi',
  capabilities: {},
  evidence: {},
  settings: {},
  bus_state: {},
  summary_1m: { hop_counts: {}, priorities: {} },
  summary_5m: { hop_counts: {}, priorities: {} },
  startup_gate_until: null,
}

beforeEach(() => {
  vi.resetModules()
  vi.doMock('@/api/client', () => ({
    knxHealthApi: {
      instances: vi.fn().mockResolvedValue({ data: [INSTANCE] }),
      history: vi.fn().mockResolvedValue({ data: { buckets: [] } }),
      unknownSources: vi.fn().mockResolvedValue({ data: [] }),
      events: vi.fn().mockResolvedValue({ data: [] }),
      getDevice: vi.fn().mockResolvedValue({ data: { passive_state: 'unknown', observations: [], monitoring: {}, check: { state: 'unknown' }, events: [] } }),
    },
    knxprojApi: { listGA: vi.fn().mockResolvedValue({ data: {} }) },
    helpApi: { index: vi.fn().mockResolvedValue({ data: { helpIds: {} } }) },
  }))
})

afterEach(() => {
  vi.doUnmock('@/api/client')
})

async function mountComponent(path, props = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const { default: Component } = await import(path)
  const wrapper = mount(Component, { props, global: { plugins: [pinia] }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

const viewHelpIds = [
  'knxdiagnostics-capabilities',
  'knxdiagnostics-bus',
  'knxdiagnostics-trend',
  'knxdiagnostics-talkers',
  'knxdiagnostics-unknown',
  'knxdiagnostics-events',
  'knxdiagnostics-settings',
]

describe('KNX diagnostics — help buttons', () => {
  it.each(viewHelpIds)('opens the help store with %s', async (helpId) => {
    const wrapper = await mountComponent('@/views/KnxDiagnosticsView.vue')
    const { useHelpStore } = await import('@/stores/help')
    await wrapper.find(`[data-testid="help-button-${helpId}"]`).trigger('click')
    expect(useHelpStore().currentHelpId).toBe(helpId)
    wrapper.unmount()
  })

  it('the device health panel links knxdevices-health', async () => {
    const wrapper = await mountComponent('@/components/knx/KnxDeviceHealthPanel.vue', { pa: '1.1.1' })
    const { useHelpStore } = await import('@/stores/help')
    await wrapper.find('[data-testid="help-button-knxdevices-health"]').trigger('click')
    expect(useHelpStore().currentHelpId).toBe('knxdevices-health')
  })
})
