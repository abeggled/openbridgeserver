import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const scanModbusUnits = vi.fn()
vi.mock('@/api/client', () => ({ adapterApi: { scanModbusUnits: (...args) => scanModbusUnits(...args) } }))

import ModbusUnitCheck from '@/components/adapters/ModbusUnitCheck.vue'

const CONFIG = { host: 'plc', port: 802 }
const units = (over = {}) => ({ data: { success: true, units: { answered: [], gateway: [], silent: [], untested: [], ...over } } })

function mountCheck(props = {}) {
  return mount(ModbusUnitCheck, {
    props: { instanceId: 'i1', config: CONFIG, ...props },
    global: { stubs: { HelpButton: true } },
  })
}
const el = (wrapper, id) => wrapper.find(`[data-testid="${id}"]`)

beforeEach(() => { scanModbusUnits.mockReset() })

describe('ModbusUnitCheck', () => {
  it.each([
    [true, 'fragt die Unit-IDs der aktiven Verknüpfungen ab', 'nur den Verbindungsaufbau'],
    [false, 'nur den Verbindungsaufbau', 'aktiven Verknüpfungen'],
  ])('describes an empty unit field for tls=%s', (tls, shown, hidden) => {
    const text = el(mountCheck({ config: { ...CONFIG, tls } }), 'modbus-unit-hint').text()
    expect(text).toContain(shown)
    expect(text).not.toContain(hidden)
    expect(text).toContain('Die Suche liest die Unit-IDs 1–247')
  })

  it.each([['7', 7], ['', null], ['0', 1], ['300', 247]])('turns the typed unit ID %s into %s', async (typed, expected) => {
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-id').setValue(typed)
    expect(wrapper.emitted('update:modelValue')).toEqual([[expected]])
  })

  it('scans 1–247 in consecutive blocks and offers the units it found', async () => {
    scanModbusUnits.mockImplementation(async (_id, _config, first) =>
      first === 1 ? units({ answered: [7], gateway: [2, 3], untested: [8] }) : units())
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-scan').trigger('click')
    await flushPromises()

    const asked = scanModbusUnits.mock.calls.flatMap(([, , first, last]) =>
      Array.from({ length: last - first + 1 }, (_, i) => first + i))
    expect(asked).toEqual(Array.from({ length: 247 }, (_, i) => i + 1))
    expect(scanModbusUnits.mock.calls[0].slice(0, 2)).toEqual(['i1', CONFIG])
    expect(wrapper.emitted('scanning')).toEqual([[true], [false]])

    const text = el(wrapper, 'modbus-unit-scan-result').text()
    expect(text).toContain('Suche beendet: 247 Unit-IDs geprüft')
    expect(text).toContain('Für 2 Unit-IDs meldet das Gateway')
    expect(text).toContain('1 Unit-IDs wurden nicht geprüft')
    expect(text).not.toContain('Keine Unit-ID gefunden')

    await el(wrapper, 'modbus-unit-found-7').trigger('click')
    expect(wrapper.emitted('update:modelValue')).toEqual([[7]])
  })

  it('says so when no unit answers', async () => {
    scanModbusUnits.mockResolvedValue(units())
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-scan').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Keine Unit-ID gefunden')
  })

  it.each([
    ['rejects', (_resolve, reject) => reject(new Error('canceled'))],
    ['still resolves', (resolve) => resolve(units({ answered: [1] }))],
  ])('stops after a cancel when the running request %s', async (_name, settle) => {
    let finish
    scanModbusUnits.mockImplementation(() => new Promise((resolve, reject) => { finish = () => settle(resolve, reject) }))
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-scan').trigger('click')
    expect(wrapper.text()).toContain('Suche läuft: 0 von 247')

    await el(wrapper, 'modbus-unit-scan-cancel').trigger('click')
    expect(scanModbusUnits.mock.calls[0][4].aborted).toBe(true)
    finish()
    await flushPromises()

    expect(scanModbusUnits).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('Suche abgebrochen: 0 von 247')
    expect(wrapper.emitted('failure')).toBeUndefined()
    expect(wrapper.emitted('scanning')).toEqual([[true], [false]])
  })

  it('stops and reports a failed connection', async () => {
    const failure = { success: false, detail: 'x', detail_code: 'modbusTlsNoResponse' }
    scanModbusUnits.mockResolvedValue({ data: failure })
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-scan').trigger('click')
    await flushPromises()

    expect(scanModbusUnits).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('failure')).toEqual([[failure]])
    expect(wrapper.text()).toContain('Suche fehlgeschlagen')
    expect(wrapper.text()).not.toContain('Keine Unit-ID gefunden')
  })

  it('reports a failed request', async () => {
    const error = new Error('network')
    scanModbusUnits.mockRejectedValue(error)
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-scan').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('failure')).toEqual([[error]])
  })

  it('aborts a running scan when the panel closes', async () => {
    scanModbusUnits.mockReturnValue(new Promise(() => {}))
    const wrapper = mountCheck()
    await el(wrapper, 'modbus-unit-scan').trigger('click')
    wrapper.unmount()
    expect(scanModbusUnits.mock.calls[0][4].aborted).toBe(true)
  })

  it('unmounts without a scan and disables the scan on request', () => {
    const wrapper = mountCheck({ disabled: true })
    expect(el(wrapper, 'modbus-unit-scan').attributes('disabled')).toBeDefined()
    expect(() => wrapper.unmount()).not.toThrow()
  })
})
