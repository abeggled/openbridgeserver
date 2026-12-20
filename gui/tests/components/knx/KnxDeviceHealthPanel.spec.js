import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

let knxHealthApi

function health(overrides = {}) {
  return {
    individual_address: '1.1.5',
    known: true,
    name: 'Dimmer',
    passive_state: 'stale',
    stale_after_s: 7200,
    last_seen_at: '2026-12-20T10:00:00+00:00',
    observations: [
      {
        adapter_instance_id: 'inst-1',
        adapter_instance_name: 'KNX A',
        individual_address: '1.1.5',
        first_seen_at: '2026-12-20T09:00:00+00:00',
        last_seen_at: '2026-12-20T10:00:00+00:00',
        last_group_address: '1/2/3',
        last_destination_individual: null,
        last_apci: 'GroupValueWrite',
        last_data_secure: true,
        last_repeated: true,
        frame_count: 4,
      },
    ],
    monitoring: { method: 'ga_read', enabled: true, adapter_instance_id: null, interval_s: 3600, timeout_s: 3, fail_threshold: 3, recover_threshold: 2, group_address: '1/2/3', passive_window_s: null, stale_after_s: null },
    check: {
      state: 'unreachable',
      alarm_active: true,
      last_checked_at: '2026-12-20T10:00:00+00:00',
      last_success_at: null,
      response_ms: null,
      consecutive_ok: 0,
      consecutive_fail: 3,
      last_method: 'ga_read',
      last_error_code: 'noResponse',
      last_error_params: { timeout_s: 3 },
      next_check_at: null,
    },
    events: [{ id: 1, ts: '2026-12-20T10:00:00+00:00', kind: 'device_unreachable', severity: 'error', code: 'device_unreachable', params: { failures: 3 } }],
    ...overrides,
  }
}

beforeEach(() => {
  vi.resetModules()
  knxHealthApi = {
    getDevice: vi.fn().mockResolvedValue({ data: health() }),
    instances: vi.fn().mockResolvedValue({ data: [{ adapter_instance_id: 'inst-1', name: 'KNX A' }] }),
    check: vi.fn().mockResolvedValue({ data: { outcome: { code: 'ok', params: {} }, check: { ...health().check, state: 'reachable', alarm_active: false } } }),
    setMonitoring: vi.fn().mockImplementation((pa, payload) => Promise.resolve({ data: payload })),
  }
  vi.doMock('@/api/client', () => ({ knxHealthApi }))
})

afterEach(() => {
  vi.doUnmock('@/api/client')
})

async function mountPanel(props = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const { default: Panel } = await import('@/components/knx/KnxDeviceHealthPanel.vue')
  const wrapper = mount(Panel, { props: { pa: '1.1.5', canEdit: true, ...props }, global: { plugins: [pinia] } })
  await flushPromises()
  return wrapper
}

describe('KnxDeviceHealthPanel (#1474)', () => {
  it('shows passive and active state, last telegram and events', async () => {
    const wrapper = await mountPanel()
    expect(knxHealthApi.getDevice).toHaveBeenCalledWith('1.1.5')
    expect(wrapper.find('[data-testid="knx-health-passive-state"]').text()).toBe('Länger still')
    expect(wrapper.find('[data-testid="knx-health-active-state"]').text()).toBe('Nicht erreichbar')
    expect(wrapper.find('[data-testid="knx-health-alarm"]').exists()).toBe(true)
    const telegram = wrapper.find('[data-testid="knx-health-last-telegram"]').text()
    expect(telegram).toContain('GroupValueWrite')
    expect(telegram).toContain('1/2/3')
    expect(telegram).toContain('Secure')
    expect(telegram).toContain('Wiederholt')
    expect(wrapper.text()).toContain('seit über 2 h')
    expect(wrapper.find('[data-testid="knx-health-cause"]').text()).toBe('Keine Antwort innerhalb von 3 s.')
    expect(wrapper.findAll('[data-testid="knx-health-event"]')).toHaveLength(1)
    expect(knxHealthApi.instances).toHaveBeenCalled()
  })

  it('shows an individual destination and no events', async () => {
    const data = health({ events: [], check: { ...health().check, last_error_code: null, response_ms: 12.5, alarm_active: false, state: 'reachable' } })
    data.observations[0] = { ...data.observations[0], last_group_address: null, last_destination_individual: '1.1.255', last_data_secure: false, last_repeated: false }
    data.monitoring.enabled = false
    knxHealthApi.getDevice.mockResolvedValue({ data })
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="knx-health-last-telegram"]').text()).toContain('1.1.255')
    expect(wrapper.text()).toContain('12.5 ms')
    expect(wrapper.text()).toContain('Keine aktive Überwachung')
    expect(wrapper.text()).toContain('Keine Diagnoseereignisse.')
    expect(wrapper.find('[data-testid="knx-health-cause"]').exists()).toBe(false)
  })

  it('shows a device that was never seen', async () => {
    knxHealthApi.getDevice.mockResolvedValue({ data: health({ observations: [], last_seen_at: null, passive_state: 'unknown', stale_after_s: undefined }) })
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="knx-health-last-telegram"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('seit über 24 h')
  })

  it('copes with sparse data', async () => {
    const data = health({ events: [{ id: 3, ts: '2026-12-20T10:00:00+00:00', kind: 'connection_lost', severity: 'warning', code: 'connection_lost', params: null }] })
    data.observations[0] = { ...data.observations[0], last_apci: '', adapter_instance_name: null }
    data.check = { ...data.check, last_error_params: null }
    data.monitoring = { method: 'none', enabled: false }
    knxHealthApi.getDevice.mockResolvedValue({ data })
    knxHealthApi.instances.mockResolvedValue({ data: null })
    knxHealthApi.check.mockResolvedValue({ data: { outcome: { code: 'busy' }, check: data.check } })
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="knx-health-last-telegram"]').text()).toContain('—')
    expect(wrapper.text()).toContain('inst-1')
    expect(wrapper.find('[data-testid="knx-health-cause"]').text()).toContain('Keine Antwort')
    expect(wrapper.find('[data-testid="knx-health-event"]').text()).toContain('KNX-Verbindung verloren')
    await wrapper.find('[data-testid="knx-health-check-now"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-health-check-result"]').text()).toBe('Eine andere Prüfung dieser Adresse läuft gerade.')
  })

  it('edits every monitoring field', async () => {
    const wrapper = await mountPanel()
    const form = wrapper.find('[data-testid="knx-health-monitoring-form"]')
    await wrapper.find('[data-testid="knx-health-enabled"]').setValue(false)
    await wrapper.find('[data-testid="knx-health-interval"]').setValue('600')
    const numbers = form.findAll('input[type="number"]')
    await numbers[1].setValue('5')
    await numbers[2].setValue('4')
    await numbers[3].setValue('3')
    await numbers[4].setValue('7200')
    await wrapper.find('[data-testid="knx-health-instance"]').setValue('inst-1')
    await wrapper.find('[data-testid="knx-health-group-address"]').setValue('')
    await form.trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setMonitoring).toHaveBeenLastCalledWith('1.1.5', expect.objectContaining({
      enabled: false, interval_s: 600, timeout_s: 5, fail_threshold: 4, recover_threshold: 3, stale_after_s: 7200, adapter_instance_id: 'inst-1', group_address: null,
    }))
  })

  it('reports when health is unavailable', async () => {
    knxHealthApi.getDevice.mockRejectedValue(new Error('503'))
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="knx-health-unavailable"]').exists()).toBe(true)
  })

  it('hides check and form for non-admins', async () => {
    const wrapper = await mountPanel({ canEdit: false })
    expect(wrapper.find('[data-testid="knx-health-check-now"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="knx-health-monitoring-form"]').exists()).toBe(false)
    expect(knxHealthApi.instances).not.toHaveBeenCalled()
  })

  it('tolerates a failing instance list', async () => {
    knxHealthApi.instances.mockRejectedValue(new Error('403'))
    const wrapper = await mountPanel()
    expect(wrapper.findAll('[data-testid="knx-health-instance"] option')).toHaveLength(1)
  })

  it('checks now and shows the outcome', async () => {
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="knx-health-check-now"]').trigger('click')
    await flushPromises()
    expect(knxHealthApi.check).toHaveBeenCalledWith('1.1.5')
    expect(wrapper.find('[data-testid="knx-health-check-result"]').text()).toBe('Antwort erhalten.')
    expect(wrapper.find('[data-testid="knx-health-active-state"]').text()).toBe('Erreichbar')
    expect(wrapper.emitted('updated')).toEqual([['1.1.5']])
  })

  it('drops a check result that arrives after the device was deselected', async () => {
    let resolveCheck
    knxHealthApi.check.mockReturnValue(new Promise((resolve) => { resolveCheck = resolve }))
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="knx-health-check-now"]').trigger('click')
    knxHealthApi.getDevice.mockRejectedValue(new Error('404'))
    await wrapper.setProps({ pa: '1.1.6' })
    await flushPromises()
    resolveCheck({ data: { outcome: { code: 'ok', params: {} }, check: health().check } })
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-health-unavailable"]').exists()).toBe(true)
  })

  it('shows a failed check request', async () => {
    knxHealthApi.check.mockRejectedValue(new Error('network'))
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="knx-health-check-now"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-health-check-result"]').text()).toBe('Die Prüfung konnte nicht angefordert werden.')
  })

  it('saves a passive group watch with window and drops the window for other methods', async () => {
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="knx-health-method"]').setValue('ga_passive')
    await wrapper.find('[data-testid="knx-health-group-address"]').setValue(' 1/515 ')
    await wrapper.find('[data-testid="knx-health-passive-window"]').setValue('900')
    await wrapper.find('[data-testid="knx-health-monitoring-form"]').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setMonitoring).toHaveBeenLastCalledWith('1.1.5', expect.objectContaining({ method: 'ga_passive', group_address: '1/515', passive_window_s: 900, stale_after_s: null }))
    expect(wrapper.emitted('updated')).toBeTruthy()

    await wrapper.find('[data-testid="knx-health-method"]').setValue('pa_check')
    expect(wrapper.find('[data-testid="knx-health-group-address"]').exists()).toBe(false)
    await wrapper.find('[data-testid="knx-health-monitoring-form"]').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setMonitoring).toHaveBeenLastCalledWith('1.1.5', expect.objectContaining({ method: 'pa_check', group_address: null, passive_window_s: null }))
  })

  it('sends an empty group address as null and a missing window as null', async () => {
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="knx-health-group-address"]').setValue('  ')
    await wrapper.find('[data-testid="knx-health-method"]').setValue('ga_passive')
    await wrapper.find('[data-testid="knx-health-monitoring-form"]').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setMonitoring).toHaveBeenLastCalledWith('1.1.5', expect.objectContaining({ group_address: null, passive_window_s: null }))
  })

  it.each([
    [{ response: { data: { detail: 'Unbekannte KNX-Adapterinstanz' } } }, 'Unbekannte KNX-Adapterinstanz'],
    [{ response: { data: { detail: [{ msg: 'x' }] } } }, 'Überwachung konnte nicht gespeichert werden.'],
  ])('shows save errors', async (error, text) => {
    knxHealthApi.setMonitoring.mockRejectedValue(error)
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="knx-health-monitoring-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-health-save-error"]').text()).toBe(text)
  })

  it('reloads for another device and ignores a stale response', async () => {
    let resolveFirst
    knxHealthApi.getDevice
      .mockReturnValueOnce(new Promise((resolve) => { resolveFirst = resolve }))
      .mockResolvedValueOnce({ data: health({ individual_address: '1.1.6', name: 'Other' }) })
    const wrapper = await mountPanel()
    await wrapper.setProps({ pa: '1.1.6' })
    await flushPromises()
    resolveFirst({ data: health({ passive_state: 'seen' }) })
    await flushPromises()
    expect(knxHealthApi.getDevice).toHaveBeenLastCalledWith('1.1.6')
    expect(wrapper.find('[data-testid="knx-health-passive-state"]').text()).toBe('Länger still')
  })

  it('ignores a stale failure', async () => {
    let rejectFirst
    knxHealthApi.getDevice
      .mockReturnValueOnce(new Promise((_, reject) => { rejectFirst = reject }))
      .mockResolvedValueOnce({ data: health() })
    const wrapper = await mountPanel()
    await wrapper.setProps({ pa: '1.1.6' })
    await flushPromises()
    rejectFirst(new Error('late'))
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-health-unavailable"]').exists()).toBe(false)
  })

  it('loads instances when edit rights appear later', async () => {
    const wrapper = await mountPanel({ canEdit: false })
    await wrapper.setProps({ canEdit: true })
    await flushPromises()
    expect(knxHealthApi.instances).toHaveBeenCalledTimes(1)
  })
})
