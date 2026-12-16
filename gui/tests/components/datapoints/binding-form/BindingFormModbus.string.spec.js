// Modbus text registers (#1548): the data format "string" in the binding form.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive, nextTick } from 'vue'
import BindingFormModbus from '@/components/datapoints/binding-form/BindingFormModbus.vue'
import { MODBUS_STRING_MAX_REGISTERS, isModbusStringFormat } from '@/utils/modbusBinding'
import de from '@/locales/de.json'

const L = de.adapters.bindingForm

function mk(cfg = {}, props = {}) {
  const state = reactive({
    address: 0, register_type: 'holding', data_format: 'uint16',
    unit_id: 1, count: 1, scale_factor: 1.0,
    poll_interval: 1.0, byte_order: 'big', word_order: 'big',
    ...cfg,
  })
  const w = mount(BindingFormModbus, { props: { cfg: state, ...props } })
  return { w, state }
}

const formatValues = w => w.find('[data-testid="modbus-data-format"]').findAll('option').map(o => o.attributes('value'))
const registerTypes = w => w.find('[data-testid="modbus-register-type"]').findAll('option').map(o => o.attributes('value'))
const wordOrderLabels = w => w.find('[data-testid="modbus-word-order"]').findAll('option').map(o => o.text())

describe('BindingFormModbus — offering the text format', () => {
  it('offers no text format for a non-STRING object', () => {
    expect(formatValues(mk({}, { dpDataType: 'FLOAT' }).w)).not.toContain('string')
  })

  it('offers the text format for a STRING object', () => {
    const { w } = mk({}, { dpDataType: 'STRING' })
    expect(formatValues(w)).toContain('string')
    expect(w.text()).toContain(L.modbusFormatString)
  })

  it('offers no text format when the binding cannot read', () => {
    expect(formatValues(mk({}, { dpDataType: 'STRING', readAllowed: false }).w)).not.toContain('string')
  })

  it('keeps the option of a stored text binding whatever the object type', () => {
    expect(formatValues(mk({ data_format: 'string' }, { dpDataType: 'INTEGER' }).w)).toContain('string')
  })
})

describe('BindingFormModbus — text format fields', () => {
  it('limits the register types to holding and input', () => {
    expect(registerTypes(mk({ data_format: 'string' }, { dpDataType: 'STRING' }).w)).toEqual(['holding', 'input'])
  })

  it('asks for the register count as a required field up to the Modbus limit', () => {
    const input = mk({ data_format: 'string', count: 10 }, { dpDataType: 'STRING' }).w.find('[data-testid="modbus-string-count"]')
    expect(input.exists()).toBe(true)
    expect(input.attributes('required')).toBeDefined()
    expect(input.attributes('max')).toBe(String(MODBUS_STRING_MAX_REGISTERS))
    expect(input.element.value).toBe('10')
  })

  it('hides the scale factor and explains the text handling', () => {
    const { w } = mk({ data_format: 'string' }, { dpDataType: 'STRING' })
    expect(w.find('[data-testid="modbus-scale"]').exists()).toBe(false)
    expect(w.find('[data-testid="modbus-string-hint"]').exists()).toBe(true)
    expect(w.text()).toContain(L.modbusStringWordOrderHint)
    expect(w.text()).toContain(L.modbusStringByteOrderHint)
  })

  it('names the word order by address order', () => {
    expect(wordOrderLabels(mk({ data_format: 'string' }, { dpDataType: 'STRING' }).w)).toEqual([
      L.modbusStringAscending,
      L.modbusStringDescending,
    ])
  })

  it('keeps the numeric fields and labels for a numeric format', () => {
    const { w } = mk({}, { dpDataType: 'STRING' })
    expect(registerTypes(w)).toEqual(['holding', 'input', 'coil', 'discrete_input'])
    expect(w.find('[data-testid="modbus-scale"]').exists()).toBe(true)
    expect(w.find('[data-testid="modbus-string-count"]').exists()).toBe(false)
    expect(w.find('[data-testid="modbus-string-hint"]').exists()).toBe(false)
    expect(wordOrderLabels(w)).toEqual([L.bigEndian, L.littleEndian])
  })

  it('links the help section on text registers', () => {
    expect(mk().w.findComponent({ name: 'HelpButton' }).props('helpId')).toBe('adapters-modbus-string')
  })
})

describe('BindingFormModbus — switching to the text format', () => {
  it('moves a coil binding to holding registers', async () => {
    const { state } = mk({ register_type: 'coil' }, { dpDataType: 'STRING' })
    state.data_format = 'string'
    await nextTick()
    expect(state.register_type).toBe('holding')
  })

  it('keeps input registers', async () => {
    const { state } = mk({ register_type: 'input' }, { dpDataType: 'STRING' })
    state.data_format = 'string'
    await nextTick()
    expect(state.register_type).toBe('input')
  })

  it('leaves the register type alone when switching back to a number', async () => {
    const { state } = mk({ data_format: 'string', register_type: 'input' }, { dpDataType: 'STRING' })
    state.data_format = 'uint16'
    await nextTick()
    state.register_type = 'coil'
    await nextTick()
    expect(state.register_type).toBe('coil')
  })

  it('restores the replaced register type when switching back to a number', async () => {
    const { state } = mk({ register_type: 'coil' }, { dpDataType: 'STRING' })
    state.data_format = 'string'
    await nextTick()
    state.data_format = 'uint16'
    await nextTick()
    expect(state.register_type).toBe('coil')
  })

  it('keeps a register type chosen while in the text format', async () => {
    const { state } = mk({ register_type: 'discrete_input' }, { dpDataType: 'STRING' })
    state.data_format = 'string'
    await nextTick()
    state.register_type = 'input'
    await nextTick()
    state.data_format = 'uint16'
    await nextTick()
    expect(state.register_type).toBe('input')
  })
})

describe('isModbusStringFormat', () => {
  it.each([
    [{ data_format: 'string' }, true],
    [{ data_format: 'uint16' }, false],
    [undefined, false],
  ])('%j → %s', (cfg, expected) => {
    expect(isModbusStringFormat(cfg)).toBe(expected)
  })
})
