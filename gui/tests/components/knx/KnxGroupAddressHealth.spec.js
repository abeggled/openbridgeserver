import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

let knxHealthApi

function health(overrides = {}) {
  return {
    group_address: '1/2/3',
    name: 'Aussentemperatur',
    datapoints: [],
    monitoring: { method: 'none', enabled: false, adapter_instance_id: null, interval_s: 3600, timeout_s: 3, fail_threshold: 3, recover_threshold: 2, passive_window_s: null, expected_source: null },
    check: { state: 'unknown', alarm_active: false, last_checked_at: null, last_error_code: null, last_error_params: {} },
    last_seen_at: null,
    last_source: null,
    ...overrides,
  }
}

function monitored(overrides = {}) {
  return health({
    monitoring: { ...health().monitoring, method: 'ga_read', enabled: false, expected_source: '1.1.5', adapter_instance_id: 'inst-1' },
    check: {
      state: 'unreachable',
      alarm_active: true,
      last_checked_at: '2026-12-20T10:00:00+00:00',
      last_error_code: 'unexpectedResponder',
      last_error_params: { responders: '1.1.9' },
    },
    last_seen_at: '2026-12-20T09:00:00+00:00',
    last_source: '1.1.9',
    ...overrides,
  })
}

beforeEach(() => {
  vi.resetModules()
  knxHealthApi = {
    setGaMonitoring: vi.fn().mockResolvedValue({ data: {} }),
    checkGa: vi.fn().mockResolvedValue({ data: { outcome: { code: 'ok', params: {} }, check: {} } }),
  }
  vi.doMock('@/api/client', () => ({ knxHealthApi }))
})

afterEach(() => {
  vi.doUnmock('@/api/client')
})

async function mountHealth(props) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const { default: Component } = await import('@/components/knx/KnxGroupAddressHealth.vue')
  const wrapper = mount(Component, {
    props: { instances: [{ adapter_instance_id: 'inst-1', name: 'KNX A' }], ...props },
    global: { plugins: [pinia] },
  })
  await flushPromises()
  return wrapper
}

const find = (wrapper, id) => wrapper.find(`[data-testid="knx-ga-health-${id}"]`)

describe('KnxGroupAddressHealth (#1474)', () => {
  it('shows an unmonitored address and sets up a passive watch first', async () => {
    const wrapper = await mountHealth({ health: health() })
    expect(find(wrapper, 'state').text()).toBe('Nicht überwacht')
    expect(find(wrapper, 'method').exists()).toBe(false)
    expect(find(wrapper, 'cause').exists()).toBe(false)
    expect(find(wrapper, 'edit').text()).toBe('Überwachen …')
    await find(wrapper, 'edit').trigger('click')
    expect(find(wrapper, 'method-select').element.value).toBe('ga_passive')
    // On/off is the checkbox (on for a new watch); the method only chooses how.
    expect(find(wrapper, 'enabled').element.checked).toBe(true)
    expect(find(wrapper, 'method-select').findAll('option').map((option) => option.element.value)).toEqual(['ga_passive', 'ga_read'])
    expect(find(wrapper, 'window').element.value).toBe('3600')
    expect(find(wrapper, 'remove').exists()).toBe(false)
    expect(find(wrapper, 'instance').findAll('option').map((option) => option.text())).toEqual(['Automatisch', 'KNX A'])
    await find(wrapper, 'expected').setValue(' 1.1.5 ')
    await find(wrapper, 'enabled').setValue(true)
    await find(wrapper, 'form').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setGaMonitoring).toHaveBeenCalledWith(expect.objectContaining({
      group_address: '1/2/3', method: 'ga_passive', enabled: true, passive_window_s: 3600, expected_source: '1.1.5',
    }))
    expect(wrapper.emitted('changed')).toEqual([['1/2/3']])
    expect(find(wrapper, 'form').exists()).toBe(false)
  })

  it('shows a paused read check with alarm, cause, last check and last telegram', async () => {
    const wrapper = await mountHealth({ health: monitored() })
    expect(find(wrapper, 'state').text()).toBe('Liefert keine Werte')
    expect(find(wrapper, 'alarm').exists()).toBe(true)
    expect(find(wrapper, 'method').text()).toContain('Aktiv lesen (GroupValueRead) · pausiert')
    expect(find(wrapper, 'cause').text()).toContain('1.1.9')
    expect(find(wrapper, 'last-seen').text()).toContain('1.1.9')
    expect(wrapper.text()).toContain('Geprüft')
    expect(find(wrapper, 'edit').text()).toBe('Überwachung bearbeiten')
    await find(wrapper, 'edit').trigger('click')
    expect(find(wrapper, 'method-select').element.value).toBe('ga_read')
    expect(find(wrapper, 'enabled').element.checked).toBe(false) // paused stays paused
    expect(find(wrapper, 'window').exists()).toBe(false)
    expect(find(wrapper, 'expected').element.value).toBe('1.1.5')
    await find(wrapper, 'expected').setValue('   ')
    await find(wrapper, 'form').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setGaMonitoring).toHaveBeenCalledWith(expect.objectContaining({
      method: 'ga_read', enabled: false, expected_source: null, passive_window_s: null, adapter_instance_id: 'inst-1',
    }))
  })

  it('shows an enabled watch without cause parameters and an empty passive window as null', async () => {
    const wrapper = await mountHealth({
      health: monitored({
        monitoring: { ...health().monitoring, method: 'ga_passive', enabled: true, passive_window_s: 600 },
        check: { state: 'unknown', alarm_active: false, last_checked_at: null, last_error_code: 'notSeenInWindow', last_error_params: null },
        last_seen_at: null,
      }),
    })
    expect(find(wrapper, 'state').text()).toBe('Ungeprüft')
    expect(find(wrapper, 'method').text()).not.toContain('pausiert')
    expect(find(wrapper, 'last-seen').exists()).toBe(false)
    await find(wrapper, 'edit').trigger('click')
    expect(find(wrapper, 'window').element.value).toBe('600')
    expect(find(wrapper, 'expected').element.value).toBe('')
    await find(wrapper, 'window').setValue('')
    await find(wrapper, 'form').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setGaMonitoring).toHaveBeenCalledWith(expect.objectContaining({ method: 'ga_passive', passive_window_s: null }))
  })

  it('shows only the fields the method and the switch use', async () => {
    const wrapper = await mountHealth({ health: health() })
    await find(wrapper, 'edit').trigger('click')
    // Passive: nothing is sent and the window is the period — no timeout, no interval.
    expect(find(wrapper, 'window').exists()).toBe(true)
    expect(find(wrapper, 'form').text()).toContain('ausgewertet wird einmal pro Fenster')
    expect(find(wrapper, 'timeout').exists()).toBe(false)
    expect(find(wrapper, 'interval').exists()).toBe(false)
    expect(find(wrapper, 'expected').attributes('placeholder')).toBe('beliebiges Gerät, z. B. 1.1.5')
    await find(wrapper, 'method-select').setValue('ga_read')
    expect(find(wrapper, 'window').exists()).toBe(false)
    expect(find(wrapper, 'timeout').exists()).toBe(true)
    expect(find(wrapper, 'interval').exists()).toBe(true)
    // Paused: no periodic run, so no interval; "check now" still uses the rest.
    await find(wrapper, 'enabled').setValue(false)
    expect(find(wrapper, 'interval').exists()).toBe(false)
    expect(find(wrapper, 'timeout').exists()).toBe(true)
  })

  it('edits every monitoring field', async () => {
    const wrapper = await mountHealth({ health: health() })
    await find(wrapper, 'edit').trigger('click')
    await find(wrapper, 'method-select').setValue('ga_read')
    await find(wrapper, 'interval').setValue('900')
    const numbers = find(wrapper, 'form').findAll('input[type="number"]')
    await numbers[1].setValue('5')
    await numbers[2].setValue('4')
    await numbers[3].setValue('3')
    await find(wrapper, 'instance').setValue('inst-1')
    await find(wrapper, 'form').trigger('submit')
    await flushPromises()
    expect(knxHealthApi.setGaMonitoring).toHaveBeenCalledWith(expect.objectContaining({
      method: 'ga_read', interval_s: 900, timeout_s: 5, fail_threshold: 4, recover_threshold: 3, adapter_instance_id: 'inst-1', passive_window_s: null,
    }))
  })

  it('shows the state of a manual check of an unmonitored address', async () => {
    const wrapper = await mountHealth({ health: health({ check: { ...health().check, state: 'reachable' } }) })
    expect(find(wrapper, 'state').text()).toBe('Liefert Werte')
  })

  it('removes the monitoring, cancels and closes the form', async () => {
    const wrapper = await mountHealth({ health: monitored() })
    await find(wrapper, 'edit').trigger('click')
    await find(wrapper, 'cancel').trigger('click')
    expect(find(wrapper, 'form').exists()).toBe(false)
    await find(wrapper, 'edit').trigger('click')
    await find(wrapper, 'edit').trigger('click')
    expect(find(wrapper, 'form').exists()).toBe(false)
    await find(wrapper, 'edit').trigger('click')
    await find(wrapper, 'remove').trigger('click')
    await flushPromises()
    expect(knxHealthApi.setGaMonitoring).toHaveBeenCalledWith({ group_address: '1/2/3' })
    expect(wrapper.emitted('changed')).toBeTruthy()
  })

  it.each([
    [{ response: { data: { detail: 'Unbekannte KNX-Adapterinstanz' } } }, 'Unbekannte KNX-Adapterinstanz'],
    [new Error('network'), 'Überwachung konnte nicht gespeichert werden.'],
  ])('shows save errors', async (error, text) => {
    knxHealthApi.setGaMonitoring.mockRejectedValue(error)
    const wrapper = await mountHealth({ health: health() })
    await find(wrapper, 'edit').trigger('click')
    await find(wrapper, 'form').trigger('submit')
    await flushPromises()
    expect(find(wrapper, 'save-error').text()).toBe(text)
    expect(find(wrapper, 'form').exists()).toBe(true)
    expect(wrapper.emitted('changed')).toBeFalsy()
  })

  it('checks now and shows the outcome', async () => {
    knxHealthApi.checkGa.mockResolvedValue({ data: { outcome: { code: 'rateLimited', params: { retry_after_s: 4 } }, check: {} } })
    const wrapper = await mountHealth({ health: health() })
    await find(wrapper, 'check').trigger('click')
    await flushPromises()
    expect(knxHealthApi.checkGa).toHaveBeenCalledWith('1/2/3')
    expect(find(wrapper, 'check-result').text()).toBe('Rate-Limit — bitte in 4 s erneut versuchen.')
    expect(wrapper.emitted('changed')).toEqual([['1/2/3']])
  })

  it('shows a check outcome without parameters and a failed check request', async () => {
    knxHealthApi.checkGa.mockResolvedValueOnce({ data: { outcome: { code: 'ok', params: null }, check: {} } })
    const wrapper = await mountHealth({ health: health() })
    await find(wrapper, 'check').trigger('click')
    await flushPromises()
    expect(find(wrapper, 'check-result').text()).toBe('Antwort erhalten.')
    knxHealthApi.checkGa.mockRejectedValueOnce(new Error('network'))
    await find(wrapper, 'check').trigger('click')
    await flushPromises()
    expect(find(wrapper, 'check-result').text()).toBe('Die Prüfung konnte nicht angefordert werden.')
  })
})
