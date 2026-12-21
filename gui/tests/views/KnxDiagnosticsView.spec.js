import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

let knxHealthApi

function summary(overrides = {}) {
  return {
    window_s: 60,
    frames_in: 100,
    repeated_in: 25,
    logical_in: 75,
    repeat_ratio: 0.25,
    frames_per_s: 1.667,
    logical_per_s: 1.25,
    frames_out: 4,
    diagnostic_out: 1,
    confirmation_errors: 2,
    confirmation_timeouts: 1,
    parse_errors: 1,
    unsupported_frames: 1,
    secure_undecodable: 0,
    connection_losses: 0,
    hop_counts: { 6: 100 },
    priorities: {},
    top_sources_frames: [{ source: '1.1.20', destination: null, frames: 80, repeated: 20 }],
    top_sources_repeated: [{ source: '1.1.20', destination: null, frames: 80, repeated: 20 }],
    top_pairs_repeated: [{ source: '1.1.20', destination: '2/1/14', frames: 50, repeated: 20 }],
    ...overrides,
  }
}

function instance(id, overrides = {}) {
  return {
    adapter_instance_id: id,
    name: `KNX ${id}`,
    connection_type: 'tunneling',
    running: true,
    connected: true,
    observer_installed: true,
    diagnosis_depth: 'cemi',
    capabilities: {
      frames: { availability: 'available', lab_verified: false },
      confirmations: { availability: 'available', lab_verified: false },
      confirmation_timeouts: { availability: 'available', lab_verified: false },
      bus_load_percent: { availability: 'unavailable', lab_verified: false },
    },
    evidence: { frames: 100, repeated_frames: 25, confirmations: 3 },
    settings: { maintenance: false, max_checks_per_minute: 6, startup_delay_s: 120, passive_stale_after_s: 86400, repeat_ratio_threshold: 0.2, repeat_min_frames: 50, confirmation_error_threshold: 5 },
    bus_state: { repeat_ratio_high: true, confirmation_errors_high: true, repeat_flag_implausible: true },
    summary_1m: summary(),
    summary_5m: summary({ window_s: 300 }),
    startup_gate_until: '2026-12-20T12:05:00+00:00',
    ...overrides,
  }
}

beforeEach(() => {
  vi.resetModules()
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  knxHealthApi = {
    instances: vi.fn().mockResolvedValue({ data: [instance('a'), instance('b', { connection_type: 'routing', connected: false, running: false, bus_state: {}, startup_gate_until: null, capabilities: { confirmations: { availability: 'unavailable' }, confirmation_timeouts: { availability: 'unavailable' } }, summary_5m: summary({ repeat_ratio: null, hop_counts: {}, top_sources_frames: [], top_sources_repeated: [], top_pairs_repeated: [] }) })] }),
    history: vi.fn().mockResolvedValue({ data: { buckets: [{ bucket_start: '2026-12-20T12:00:00+00:00', frames_in: 3, repeated_in: 1, logical_in: 2, frames_out: 0, confirmation_errors: 0, confirmation_timeouts: 0, parse_errors: 0 }] } }),
    unknownSources: vi.fn().mockResolvedValue({ data: [{ individual_address: '15.15.1', last_seen_at: '2026-12-20T12:00:00+00:00', observations: [{ last_apci: 'GroupValueWrite' }] }] }),
    events: vi.fn().mockResolvedValue({
      data: [
        { id: 2, ts: '2026-12-20T12:00:00+00:00', kind: 'bus_repeat_ratio_high', severity: 'warning', individual_address: '1.1.20', group_address: '2/1/14', code: 'bus_repeat_ratio_high', params: { ratio: 0.25, destination: '2/1/14' } },
        { id: 1, ts: '2026-12-20T11:00:00+00:00', kind: 'connection_lost', severity: 'warning', individual_address: null, group_address: null, code: 'connection_lost', params: null },
      ],
    }),
    setSettings: vi.fn().mockImplementation((id, data) => Promise.resolve({ data })),
    groupAddresses: vi.fn().mockResolvedValue({ data: [gaHealth()] }),
    setGaMonitoring: vi.fn().mockResolvedValue({ data: {} }),
    checkGa: vi.fn(),
  }
  vi.doMock('@/api/client', () => ({ knxHealthApi, knxprojApi: { listGA: vi.fn().mockResolvedValue({ data: { items: [], group_address_style: 'ThreeLevel' } }) } }))
})

afterEach(() => {
  vi.useRealTimers()
  vi.doUnmock('@/api/client')
})

function gaHealth(overrides = {}) {
  return {
    group_address: '1/2/3',
    name: 'Aussentemperatur',
    datapoints: [{ id: 'dp-1', name: 'Temperatur aussen' }],
    monitoring: { method: 'ga_passive', enabled: true, adapter_instance_id: null, interval_s: 3600, timeout_s: 3, fail_threshold: 3, recover_threshold: 2, passive_window_s: 3600, expected_source: null },
    check: { state: 'reachable', alarm_active: false, last_checked_at: null, last_error_code: null, last_error_params: {} },
    last_seen_at: null,
    last_source: null,
    ...overrides,
  }
}

async function mountView() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const { default: View } = await import('@/views/KnxDiagnosticsView.vue')
  const wrapper = mount(View, {
    global: { plugins: [pinia], stubs: { RouterLink: { props: ['to'], template: '<a :data-to="JSON.stringify(to)"><slot /></a>' } } },
  })
  await flushPromises()
  return wrapper
}

describe('KnxDiagnosticsView (#1474)', () => {
  it('shows capabilities, rates, alarms, talkers, unknown sources and events', async () => {
    const wrapper = await mountView()
    expect(knxHealthApi.history).toHaveBeenCalledWith('a', 60)
    expect(knxHealthApi.events).toHaveBeenCalledWith({ instance_id: 'a', limit: 100 })
    expect(wrapper.find('[data-testid="knx-diag-depth"]').text()).toBe('cEMI-Ebene')
    expect(wrapper.find('[data-testid="knx-diag-cap-bus_load_percent"]').text()).toBe('Nicht verfügbar')
    expect(wrapper.find('[data-testid="knx-diag-startup-gate"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-diag-repeat-implausible"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-diag-alarm-repeat"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-diag-alarm-confirmation"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-diag-rate-repeatRatio"]').text()).toContain('25 %')
    expect(wrapper.find('[data-testid="knx-diag-rate-parseErrors"]').text()).toContain('2')
    expect(wrapper.find('[data-testid="knx-diag-rate-confirmationErrors"]').text()).toContain('2')
    expect(wrapper.find('[data-testid="knx-diag-hops"]').text()).toContain('6:100')
    expect(wrapper.find('[data-testid="knx-diag-talkers-repeatedPairs"]').text()).toContain('1.1.20 → 2/1/14')
    expect(wrapper.find('[data-testid="knx-diag-unknown-15.15.1"]').exists()).toBe(true)
    const events = wrapper.findAll('[data-testid="knx-diag-event"]')
    expect(events[0].text()).toContain('Wiederholungsquote über Schwelle (25 %)')
    expect(events[0].text()).toContain('2/1/14')
    expect(events[1].text()).toContain('KNX-Verbindung verloren')
    expect(wrapper.find('[data-testid="knx-diag-evidence"]').text()).toContain('100 Frames')
  })

  it('lists the monitored group addresses with their datapoints and reloads after a change', async () => {
    const wrapper = await mountView()
    expect(knxHealthApi.groupAddresses).toHaveBeenCalledWith()
    const row = wrapper.find('[data-testid="knx-diag-ga-1/2/3"]')
    expect(row.text()).toContain('1/2/3')
    expect(row.text()).toContain('Aussentemperatur')
    const link = row.find('[data-testid="knx-diag-ga-datapoint"]')
    expect(link.text()).toBe('Temperatur aussen')
    expect(JSON.parse(link.attributes('data-to'))).toEqual({ name: 'DataPointDetail', params: { id: 'dp-1' } })
    expect(row.find('[data-testid="knx-ga-health-state"]').text()).toBe('Liefert Werte')
    const calls = knxHealthApi.groupAddresses.mock.calls.length
    knxHealthApi.groupAddresses.mockResolvedValue({ data: [gaHealth({ name: '', datapoints: [] })] })
    row.findComponent({ name: 'KnxGroupAddressHealth' }).vm.$emit('changed', '1/2/3')
    await flushPromises()
    expect(knxHealthApi.groupAddresses.mock.calls.length).toBe(calls + 1)
    expect(wrapper.find('[data-testid="knx-diag-ga-1/2/3"]').findAll('[data-testid="knx-diag-ga-datapoint"]')).toHaveLength(0)
  })

  it('switches instances and marks unavailable rates', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-testid="knx-diag-instance-b"]').trigger('click')
    await flushPromises()
    expect(knxHealthApi.history).toHaveBeenLastCalledWith('b', 60)
    expect(wrapper.find('[data-testid="knx-diag-rate-confirmationErrors"]').text()).toContain('n. v.')
    expect(wrapper.find('[data-testid="knx-diag-rate-repeatRatio"]').text()).toContain('—')
    expect(wrapper.find('[data-testid="knx-diag-hops"]').text()).toContain('—')
    expect(wrapper.text()).toContain('Nicht gestartet')
    expect(wrapper.find('[data-testid="knx-diag-talkers-frames"]').exists()).toBe(false)
  })

  it('discards a late history response of a previously selected instance', async () => {
    const wrapper = await mountView()
    let finish
    knxHealthApi.history.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve({ data: { buckets: [] } }) }))
    await wrapper.find('[data-testid="knx-diag-refresh"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="knx-diag-instance-b"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-bus-trend-empty"]').exists()).toBe(false)
    finish()
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-bus-trend-empty"]').exists()).toBe(false)
  })

  it('discards a late event list of a previously selected instance', async () => {
    const wrapper = await mountView()
    let finish
    knxHealthApi.events.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve({ data: [] }) }))
    await wrapper.find('[data-testid="knx-diag-refresh"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="knx-diag-instance-b"]').trigger('click')
    await flushPromises()
    expect(knxHealthApi.events).toHaveBeenLastCalledWith({ instance_id: 'b', limit: 100 })
    const shown = wrapper.text()
    expect(shown).toContain('15.15.1')
    finish()
    await flushPromises()
    expect(wrapper.text()).toBe(shown)
  })

  it('keeps a late group address list out of the reload after a monitoring change', async () => {
    const wrapper = await mountView()
    let finish
    knxHealthApi.groupAddresses.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve({ data: [gaHealth()] }) }))
    await wrapper.find('[data-testid="knx-diag-refresh"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="knx-ga-health-edit"]').trigger('click')
    await wrapper.find('[data-testid="knx-ga-health-method-select"]').setValue('ga_read')
    knxHealthApi.groupAddresses.mockResolvedValue({ data: [gaHealth({ monitoring: { ...gaHealth().monitoring, method: 'ga_read' } })] })
    await wrapper.find('[data-testid="knx-ga-health-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-ga-health-method"]').text()).toBe('Aktiv lesen (GroupValueRead)')
    finish()
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-ga-health-method"]').text()).toBe('Aktiv lesen (GroupValueRead)')
  })

  it('says so when group addresses fall back to three-level notation', async () => {
    const { knxprojApi } = await import('@/api/client')
    knxprojApi.listGA.mockRejectedValueOnce(new Error('offline'))
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="ga-style-notice"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-diag-ga-1/2/3"]').text()).toContain('1/2/3')
  })

  it('shows no style notice when the project style is known', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="ga-style-notice"]').exists()).toBe(false)
  })

  it('copes with an instance without capabilities or distributions', async () => {
    knxHealthApi.instances.mockResolvedValue({
      data: [instance('a', { capabilities: undefined, evidence: {}, summary_5m: summary({ hop_counts: undefined, top_sources_frames: undefined }) })],
    })
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-diag-cap-frames"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="knx-diag-hops"]').text()).toContain('—')
    expect(wrapper.find('[data-testid="knx-diag-evidence"]').text()).toContain('0 Frames')
    expect(wrapper.find('[data-testid="knx-diag-talkers-frames"]').exists()).toBe(false)
  })

  it('shows a disconnected running instance', async () => {
    knxHealthApi.instances.mockResolvedValue({ data: [instance('a', { connected: false })] })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('Getrennt')
    expect(wrapper.find('[data-testid="knx-diag-instances"]').exists()).toBe(false)
  })

  it('changes the history range', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-testid="knx-diag-history-range"]').setValue('1440')
    await flushPromises()
    expect(knxHealthApi.history).toHaveBeenLastCalledWith('a', 1440)
  })

  it('shows the empty state without instances', async () => {
    knxHealthApi.instances.mockResolvedValue({ data: [] })
    knxHealthApi.unknownSources.mockResolvedValue({ data: [] })
    knxHealthApi.events.mockResolvedValue({ data: [] })
    knxHealthApi.groupAddresses.mockResolvedValue({ data: [] })
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-diag-empty"]').exists()).toBe(true)
    expect(knxHealthApi.history).not.toHaveBeenCalled()
    expect(knxHealthApi.events).toHaveBeenCalledWith({ limit: 100 })
  })

  it('tolerates empty responses', async () => {
    knxHealthApi.instances.mockResolvedValue({ data: null })
    knxHealthApi.unknownSources.mockResolvedValue({ data: null })
    knxHealthApi.events.mockResolvedValue({ data: null })
    knxHealthApi.groupAddresses.mockResolvedValue({ data: null })
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-diag-empty"]').exists()).toBe(true)
  })

  it('handles missing history buckets and empty lists', async () => {
    knxHealthApi.history.mockResolvedValue({ data: {} })
    knxHealthApi.unknownSources.mockResolvedValue({ data: [] })
    knxHealthApi.events.mockResolvedValue({ data: [] })
    knxHealthApi.groupAddresses.mockResolvedValue({ data: [] })
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-diag-ga-empty"]').text()).toContain('KNX-Binding eines Datenpunkts')
    expect(wrapper.find('[data-testid="knx-bus-trend-empty"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Alle beobachteten Adressen sind im Projekt.')
  })

  it.each([
    [{ response: { status: 403, data: { detail: 'Forbidden' } } }, 'Forbidden'],
    [new Error('network'), 'KNX-Diagnose konnte nicht geladen werden.'],
  ])('shows load errors', async (error, text) => {
    knxHealthApi.instances.mockRejectedValue(error)
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="knx-diag-error"]').text()).toBe(text)
  })

  it('saves instance settings', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-testid="knx-diag-maintenance"]').setValue(true)
    await wrapper.find('[data-testid="knx-diag-setting-max_checks_per_minute"]').setValue('3')
    await wrapper.find('[data-testid="knx-diag-settings"] form').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setSettings).toHaveBeenCalledWith('a', expect.objectContaining({ maintenance: true, max_checks_per_minute: 3 }))
  })

  it('keeps a late settings response of one instance out of the form of another', async () => {
    let finish
    knxHealthApi.setSettings.mockImplementationOnce((id, data) => new Promise((resolve) => { finish = () => resolve({ data }) }))
    const wrapper = await mountView()
    await wrapper.find('[data-testid="knx-diag-maintenance"]').setValue(true)
    await wrapper.find('[data-testid="knx-diag-settings"] form').trigger('submit')
    await wrapper.find('[data-testid="knx-diag-instance-b"]').trigger('click')
    await flushPromises()
    finish()
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-diag-maintenance"]').element.checked).toBe(false)
    await wrapper.find('[data-testid="knx-diag-settings"] form').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setSettings.mock.calls.at(-1)).toEqual(['b', expect.objectContaining({ maintenance: false })])
  })

  it('discards a late instance list from a refresh that started before a save', async () => {
    const wrapper = await mountView()
    let finish
    knxHealthApi.instances.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve({ data: [instance('a'), instance('b')] }) }))
    await wrapper.find('[data-testid="knx-diag-refresh"]').trigger('click')
    await flushPromises()
    const saved = instance('a')
    saved.settings = { ...saved.settings, maintenance: true }
    knxHealthApi.instances.mockResolvedValue({ data: [saved, instance('b')] })
    await wrapper.find('[data-testid="knx-diag-maintenance"]').setValue(true)
    await wrapper.find('[data-testid="knx-diag-settings"] form').trigger('submit')
    await flushPromises()
    await wrapper.find('[data-testid="knx-diag-instance-b"]').trigger('click')
    await flushPromises()
    finish()
    await flushPromises()
    await wrapper.find('[data-testid="knx-diag-instance-a"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-diag-maintenance"]').element.checked).toBe(true)
  })

  it.each([
    [{ response: { data: { detail: 'Invalid' } } }, 'Invalid'],
    [{ response: { data: { detail: [] } } }, 'Einstellungen konnten nicht gespeichert werden.'],
  ])('shows settings errors', async (error, text) => {
    knxHealthApi.setSettings.mockRejectedValue(error)
    const wrapper = await mountView()
    await wrapper.find('[data-testid="knx-diag-settings"] form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="knx-diag-settings-error"]').text()).toBe(text)
  })

  it('refreshes periodically and stops on unmount', async () => {
    const wrapper = await mountView()
    expect(knxHealthApi.instances).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(knxHealthApi.instances).toHaveBeenCalledTimes(2)
    await wrapper.find('[data-testid="knx-diag-refresh"]').trigger('click')
    await flushPromises()
    expect(knxHealthApi.instances).toHaveBeenCalledTimes(3)
    wrapper.unmount()
    vi.advanceTimersByTime(20000)
    expect(knxHealthApi.instances).toHaveBeenCalledTimes(3)
  })
})
