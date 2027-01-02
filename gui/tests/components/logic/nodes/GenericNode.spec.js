import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const { HANDLE_STUB, removeNodesMock, updateNodeDataMock } = vi.hoisted(() => ({
  HANDLE_STUB:       { template: '<div class="handle" :data-type="type" :data-id="id" />', props: ['type', 'id', 'position', 'style'] },
  removeNodesMock:   vi.fn(),
  updateNodeDataMock: vi.fn(),
}))

vi.mock('@vue-flow/core', () => ({
  Handle:     HANDLE_STUB,
  Position:   { Left: 'left', Right: 'right' },
  useVueFlow: () => ({ removeNodes: removeNodesMock, updateNodeData: updateNodeDataMock }),
}))

async function mountGN(type, data = {}, extraProps = {}) {
  const { default: GenericNode } = await import('@/components/logic/nodes/GenericNode.vue')
  return mount(GenericNode, {
    props: { id: 'gn-1', type, data, ...extraProps },
    global: { stubs: { Handle: HANDLE_STUB } },
  })
}

describe('GenericNode — label from NODE_DEFS', () => {
  beforeEach(() => { removeNodesMock.mockClear(); updateNodeDataMock.mockClear() })

  it('shows "Festwert" for const_value', async () => {
    const w = await mountGN('const_value')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Festwert')
  })

  it('shows "AND" for and type', async () => {
    const w = await mountGN('and')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('AND')
  })

  it('shows "Klemme" for merge type', async () => {
    const w = await mountGN('merge')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Klemme')
  })

  it('falls back to type string for unknown type', async () => {
    const w = await mountGN('mystery_node')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('mystery_node')
  })

  it('exposes the full heading when its fixed-width display is truncated', async () => {
    // The tooltip carries the heading plus the rename hint (#1157), so a
    // truncated title is still readable and the gesture is discoverable.
    const w = await mountGN('substring_extractor')
    await flushPromises()
    expect(w.find('.gn-title').attributes('title')).toContain(w.find('.gn-title').text())
  })
})

describe('GenericNode — handles', () => {
  it('renders no target handles for const_value (no inputs)', async () => {
    const w = await mountGN('const_value')
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.length).toBe(0)
  })

  it('renders 1 source handle for const_value', async () => {
    const w = await mountGN('const_value')
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.length).toBe(1)
  })

  it('renders 2 target handles for and type', async () => {
    const w = await mountGN('and')
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.length).toBe(2)
  })

  it('renders dynamic input count for AND gate (input_count=4)', async () => {
    const w = await mountGN('and', { input_count: 4 })
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.length).toBe(4)
  })

  it('renders 2 target handles for merge type', async () => {
    const w = await mountGN('merge')
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.length).toBe(2)
  })

  it('renders dynamic input count for merge (input_count=5)', async () => {
    const w = await mountGN('merge', { input_count: 5 })
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.length).toBe(5)
  })

  it('shows "Änderungsfilter" label and renders 1 target + 2 source handles for change_filter', async () => {
    const w = await mountGN('change_filter')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Änderungsfilter')
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(targets.length).toBe(1)
    expect(sources.length).toBe(2)
  })

  it('shows "Alarm mit Quittierung" with its four inputs and six outputs (#1588)', async () => {
    const w = await mountGN('alarm_ack')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Alarm mit Quittierung')
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(targets.map(h => h.attributes('data-id'))).toEqual(['alarm', 'ack', 'message', 'interval'])
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['notify', 'text', 'active', 'unacked', 'count', 'acked'])
    for (const label of ['Quittierung', 'Intervall (min)', 'Melden', 'Unquittiert', 'Anzahl', 'Quittiert']) {
      expect(w.text()).toContain(label)
    }
  })

  it('shows "Flankenerkennung" label and renders 2 target + 3 source handles for edge_detect', async () => {
    const w = await mountGN('edge_detect')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Flankenerkennung')
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(targets.map(h => h.attributes('data-id'))).toEqual(['in', 'reset'])
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['out', 'rising', 'falling'])
  })

  it('renders the localized countdown card with the ports of the backend definition', async () => {
    const w = await mountGN('countdown')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Countdown')
    const ids = type => w.findAll(`.handle[data-type="${type}"]`).map(h => h.attributes('data-id'))
    expect(ids('target')).toEqual(['start', 'hours', 'minutes', 'seconds', 'stop', 'pause', 'default_text'])
    expect(ids('source')).toEqual(['hours', 'minutes', 'seconds', 'text', 'remaining_s', 'percent', 'running', 'finished', 'aborted'])
    for (const label of ['Ruhetext', 'Restzeit (s)', 'Fortschritt (%)', 'Abgelaufen', 'Abgebrochen']) {
      expect(w.text()).toContain(label)
    }
    expect(w.text()).not.toContain('logic.')
  })

  it.each([
    [{}, 'Neu starten'],
    [{ restart_policy: 'extend' }, 'Zeit addieren'],
    [{ restart_policy: 'future_policy' }, 'future_policy'],
  ])('shows the restart policy of a countdown with %j', async (data, text) => {
    const w = await mountGN('countdown', data)
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe(text)
  })

  it('prefixes the edge_detect trigger ports so they differ from the settings', async () => {
    const w = await mountGN('edge_detect')
    await flushPromises()
    const labels = w.findAll('.gn-port-right').map(p => p.text())
    expect(labels).toEqual(['Ausgang', 'Trigger-Steigend', 'Trigger-Fallend'])
  })

  it('renders all three edge_detect outputs by default', async () => {
    const w = await mountGN('edge_detect')
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['out', 'rising', 'falling'])
  })

  it('drops the edge_detect value output when neither direction sends one', async () => {
    const w = await mountGN('edge_detect', { on_rising: 'trigger', on_falling: 'trigger' })
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['rising', 'falling'])
  })

  it('keeps the edge_detect value output while one direction still sends', async () => {
    const rising = await mountGN('edge_detect', { on_rising: 'value', on_falling: 'trigger' })
    await flushPromises()
    expect(rising.findAll('.handle').filter(h => h.attributes('data-type') === 'source').map(h => h.attributes('data-id')))
      .toEqual(['out', 'rising', 'falling'])

    const falling = await mountGN('edge_detect', { on_rising: 'trigger', on_falling: 'value' })
    await flushPromises()
    expect(falling.findAll('.handle').filter(h => h.attributes('data-type') === 'source').map(h => h.attributes('data-id')))
      .toEqual(['out', 'rising', 'falling'])
  })

  it('keeps the edge_detect value output for a setting the runtime still sends on', async () => {
    // The executor treats anything other than off/trigger as value-sending, so
    // an imported or future setting must not hide a handle it actually drives.
    const w = await mountGN('edge_detect', { on_rising: 'both', on_falling: 'trigger' })
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.map(h => h.attributes('data-id'))).toContain('out')
  })

  it('drops an edge_detect trigger output for a direction that is off', async () => {
    const noRising = await mountGN('edge_detect', { on_rising: 'off' })
    await flushPromises()
    expect(noRising.findAll('.handle').filter(h => h.attributes('data-type') === 'source').map(h => h.attributes('data-id')))
      .toEqual(['out', 'falling'])

    const noFalling = await mountGN('edge_detect', { on_falling: 'off' })
    await flushPromises()
    expect(noFalling.findAll('.handle').filter(h => h.attributes('data-type') === 'source').map(h => h.attributes('data-id')))
      .toEqual(['out', 'rising'])
  })

  it('leaves an edge_detect with both directions off without any output', async () => {
    const w = await mountGN('edge_detect', { on_rising: 'off', on_falling: 'off' })
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources).toHaveLength(0)
    // The two inputs stay — the block still tracks its level.
    expect(w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')).toHaveLength(2)
  })

  it('renders two default source handles for decision', async () => {
    const w = await mountGN('decision')
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['out_1', 'out_2'])
  })

  it('renders decision source handles from configured conditions', async () => {
    const w = await mountGN('decision', {
      conditions: JSON.stringify([
        { handle: 'low', name: 'Low' },
        { handle: 'ok', name: 'OK' },
        { handle: 'high', name: 'High' },
      ]),
    })
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['low', 'ok', 'high'])
    expect(w.text()).toContain('Low')
    expect(w.text()).toContain('High')
  })

  it('renders decision source handles from array-backed conditions', async () => {
    const w = await mountGN('decision', {
      conditions: [
        { handle: 'out_10', name: 'Warm' },
        { handle: 'out_20', name: 'Cold' },
      ],
    })
    await flushPromises()
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['out_10', 'out_20'])
    expect(w.text()).toContain('Warm')
    expect(w.text()).toContain('Cold')
  })
})

describe('GenericNode — sensor_watchdog', () => {
  it('shows "Sensor Watchdog" label', async () => {
    const w = await mountGN('sensor_watchdog')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Sensor Watchdog')
  })

  it('defaults to one value+changed input pair, one output plus the two fixed fault outputs when unconfigured', async () => {
    const w = await mountGN('sensor_watchdog')
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(targets.map(h => h.attributes('data-id'))).toEqual(['in_1', 'in_1_changed'])
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['out_1', 'fault_text', 'fault_trigger'])
  })

  it('derives the port count from the length of the inputs array, not a separate count field', async () => {
    const w = await mountGN('sensor_watchdog', {
      inputs: [
        { label: 'Sensor A', timeout_s: 10 },
        { label: 'Sensor B', timeout_s: 20 },
        { label: 'Sensor C', timeout_s: 30 },
      ],
    })
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    const sources = w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')
    expect(targets.map(h => h.attributes('data-id'))).toEqual([
      'in_1', 'in_1_changed', 'in_2', 'in_2_changed', 'in_3', 'in_3_changed',
    ])
    expect(sources.map(h => h.attributes('data-id'))).toEqual(['out_1', 'out_2', 'out_3', 'fault_text', 'fault_trigger'])
  })

  it('parses a JSON-string inputs config the same as an array (persistence shape)', async () => {
    const w = await mountGN('sensor_watchdog', {
      inputs: JSON.stringify([{ label: 'A', timeout_s: 10 }, { label: 'B', timeout_s: 10 }]),
    })
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.map(h => h.attributes('data-id'))).toEqual(['in_1', 'in_1_changed', 'in_2', 'in_2_changed'])
  })

  it('uses the configured per-input label for its in_N and out_N port, falling back to a generic name', async () => {
    const w = await mountGN('sensor_watchdog', {
      inputs: [{ label: 'Fensterkontakt', timeout_s: 10 }, { timeout_s: 10 }],
    })
    await flushPromises()
    const leftLabels = w.findAll('.gn-port-left').map(p => p.text())
    const rightLabels = w.findAll('.gn-port-right').map(p => p.text())
    expect(leftLabels).toContain('Fensterkontakt')
    expect(rightLabels).toContain('Fensterkontakt')
    expect(leftLabels).toContain('IN 2')
  })

  it('labels the changed handle from the row label, falling back to a generic name', async () => {
    const w = await mountGN('sensor_watchdog', {
      inputs: [{ label: 'Fensterkontakt', timeout_s: 10 }, { timeout_s: 10 }],
    })
    await flushPromises()
    const leftLabels = w.findAll('.gn-port-left').map(p => p.text())
    expect(leftLabels).toContain('Fensterkontakt: Geändert')
    expect(leftLabels).toContain('IN 2 Geändert')
  })

  it('clamps more than 10 configured inputs to 10 value+changed port pairs', async () => {
    const w = await mountGN('sensor_watchdog', {
      inputs: Array.from({ length: 15 }, (_, i) => ({ label: `S${i + 1}`, timeout_s: 10 })),
    })
    await flushPromises()
    const targets = w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')
    expect(targets.length).toBe(20)
    expect(targets.map(h => h.attributes('data-id'))).not.toContain('in_11')
    expect(targets.map(h => h.attributes('data-id'))).not.toContain('in_11_changed')
  })

  it('shows the input count in the summary line', async () => {
    const w = await mountGN('sensor_watchdog', {
      inputs: [{ timeout_s: 10 }, { timeout_s: 10 }],
    })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('2 Eingänge')
  })
})

describe('GenericNode — summary', () => {
  it('shows summary for const_value', async () => {
    const w = await mountGN('const_value', { data_type: 'number', value: '42' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('42')
  })

  it('shows both edge values for edge_detect, localized, by default', async () => {
    const w = await mountGN('edge_detect')
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Wahr  \u2193 Falsch')
  })

  it('localizes real JSON booleans from an imported graph', async () => {
    // LogicGraphImport accepts node data verbatim, so the values may be actual
    // booleans rather than the "true"/"false" strings the editor writes.
    const w = await mountGN('edge_detect', { value_rising: true, value_falling: false })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Wahr  \u2193 Falsch')
  })

  it('shows an explicit null edge value as what the executor sends', async () => {
    // The executor reads d.get(key, default): the key exists, so the 'true'
    // default does not apply and _to_bool(None) is False.
    const w = await mountGN('edge_detect', { value_rising: null, value_falling: null })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Falsch  \u2193 Falsch')
  })

  it('still takes the schema default when the edge value is absent', async () => {
    const w = await mountGN('edge_detect', {})
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Wahr  \u2193 Falsch')
  })

  it('keeps a collection shape under an uncoerced data_type', async () => {
    // _coerce_typed_value passes the value through untouched, so it is still a
    // list; a template literal would render "1" and "[object Object]".
    const w = await mountGN('edge_detect', { data_type: 42, value_rising: [1], value_falling: { a: 2 } })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 [1]  \u2193 {"a":2}')
  })

  it('shows an explicit null data_type as uncoerced and empty', async () => {
    // _coerce_typed_value returns an unrecognised data_type untouched.
    const w = await mountGN('edge_detect', { data_type: null, value_rising: 'off', value_falling: null })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 off  \u2193')
  })

  it('shows a non-boolean edge_detect value verbatim', async () => {
    const w = await mountGN('edge_detect', { data_type: 'number', value_rising: '1', value_falling: '0' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 1  \u2193 0')
  })

  it('shows what a number edge_detect will actually send, not the raw import', async () => {
    // LogicGraphImport accepts native JSON values; GraphExecutor._to_num maps
    // a real boolean to 1/0 and makes float() raise on a collection, so the
    // card must not print "true"/"1" from JavaScript stringification.
    const w = await mountGN('edge_detect', { data_type: 'number', value_rising: true, value_falling: [1] })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 1  \u2193 0')
  })

  it('shows a string edge_detect value verbatim, without the numeric rule', async () => {
    const w = await mountGN('edge_detect', { data_type: 'string', value_rising: 'AN', value_falling: 'AUS' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 AN  \u2193 AUS')
  })

  it('stringifies an imported collection on a string edge_detect card', async () => {
    const w = await mountGN('edge_detect', { data_type: 'string', value_rising: [1], value_falling: { a: 1 } })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe("\u2191 [1]  \u2193 {'a': 1}")
  })

  it('leaves an unknown data_type untouched on the card', async () => {
    // _coerce_typed_value returns anything but bool/number/string unchanged.
    const w = await mountGN('edge_detect', { data_type: 'auto', value_rising: 'raw', value_falling: 'x' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 raw  \u2193 x')
  })

  it('shows what a boolean edge_detect will actually send, not the raw spelling', async () => {
    // With data_type bool the executor coerces ANY value through _to_bool, so
    // "JA" is sent as true — showing it verbatim would misstate the output.
    const w = await mountGN('edge_detect', { value_rising: 'JA', value_falling: 'NEIN' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Wahr  \u2193 Wahr')
  })

  it('follows the backend for an imported collection value', async () => {
    // bool([0]) is True, so the card must not read the "0" of its string form.
    const w = await mountGN('edge_detect', { value_rising: [0], value_falling: [] })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Wahr  \u2193 Falsch')
  })

  it('localizes backend boolean spellings on the card', async () => {
    const w = await mountGN('edge_detect', { value_rising: 'False', value_falling: 'off' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Falsch  \u2193 Falsch')
  })

  it('omits an edge_detect direction that is switched off', async () => {
    const rising = await mountGN('edge_detect', { on_falling: 'off', data_type: 'number', value_rising: '1' })
    await flushPromises()
    expect(rising.find('.gn-summary').text()).toBe('\u2191 1')

    const falling = await mountGN('edge_detect', { on_rising: 'off', data_type: 'number', value_falling: '0' })
    await flushPromises()
    expect(falling.find('.gn-summary').text()).toBe('\u2193 0')
  })

  it('shows an em dash for an edge_detect direction that only pulses', async () => {
    const w = await mountGN('edge_detect', { on_falling: 'trigger' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 Wahr  \u2193 \u2014')
  })

  it('marks both edge_detect directions with an em dash when neither sends', async () => {
    const w = await mountGN('edge_detect', { on_rising: 'trigger', on_falling: 'trigger' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('\u2191 \u2014  \u2193 \u2014')
  })

  it('shows an empty edge_detect summary when both directions are off', async () => {
    const w = await mountGN('edge_detect', { on_rising: 'off', on_falling: 'off' })
    await flushPromises()
    expect(w.find('.gn-summary').exists()).toBe(false)
  })

  it('shows formula for math_formula', async () => {
    const w = await mountGN('math_formula', { formula: 'a * 2' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('a * 2')
    expect(w.find('.gn-summary').attributes('title')).toBe('a * 2')
  })

  it('shows compare summary: A > B by default', async () => {
    const w = await mountGN('compare')
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('A > B')
  })

  it('shows delay_s for timer_delay', async () => {
    const w = await mountGN('timer_delay', { delay_s: 5 })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('5')
  })

  it('shows value-sequence step summary and its control handles', async () => {
    const w = await mountGN('value_sequence', { run_mode: 'repeat_count', steps: [{}, {}] })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('2')
    expect(w.findAll('.handle').filter(h => h.attributes('data-type') === 'target')).toHaveLength(2)
    expect(w.findAll('.handle').filter(h => h.attributes('data-type') === 'source')).toHaveLength(0)
  })

  it('falls back to the configured value-sequence mode when it is not translated', async () => {
    const w = await mountGN('value_sequence', { run_mode: 'custom', steps: JSON.stringify([{}]) })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('custom')
  })

  it('shows decision rule count summary', async () => {
    const w = await mountGN('decision', {
      conditions: JSON.stringify([
        { handle: 'a', name: 'A' },
        { handle: 'b', name: 'B' },
        { handle: 'c', name: 'C' },
      ]),
    })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('3 Regeln')
  })

  it('shows mapping output type and rule count summary', async () => {
    const w = await mountGN('value_mapping', {
      output_type: 'int',
      rules: JSON.stringify([
        { name: 'A' },
        { name: 'B' },
      ]),
    })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('int')
    expect(w.find('.gn-summary').text()).toContain('2 Regeln')
  })

  it('counts array-backed decision and mapping rules in summaries', async () => {
    const decision = await mountGN('decision', {
      conditions: [{ handle: 'a' }, { handle: 'b' }, { handle: 'c' }],
    })
    await flushPromises()
    expect(decision.find('.gn-summary').text()).toContain('3 Regeln')

    const mapping = await mountGN('value_mapping', {
      output_type: 'float',
      rules: [{ result: '1' }, { result: '2' }, { result: '3' }, { result: '4' }],
    })
    await flushPromises()
    expect(mapping.find('.gn-summary').text()).toContain('4 Regeln')
  })

  it('shows host for host_check', async () => {
    const w = await mountGN('host_check', { host: '192.168.1.1' })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toContain('192.168.1.1')
  })

  it('shows — for host_check with no host configured', async () => {
    const w = await mountGN('host_check', {})
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('—')
  })

  it('shows datetime outputs and configured or default format summaries', async () => {
    const configured = await mountGN('datetime', { custom_format: 'yyyy/MM/dd' })
    await flushPromises()
    expect(configured.find('.gn-title').text()).toBe('Datum/Zeit')
    expect(configured.find('.gn-summary').text()).toBe('yyyy/MM/dd')
    expect(configured.findAll('.handle').map(handle => handle.attributes('data-id'))).toEqual(['date', 'time', 'custom', 'unix_s'])
    expect(configured.findAll('.gn-port-right').at(-1).text()).toBe('Unixzeit (s)')

    const defaults = await mountGN('datetime')
    await flushPromises()
    expect(defaults.find('.gn-summary').text()).toBe('EEEE, MMMM d, yyyy HH:mm:ss')
  })
})

describe('GenericNode — debug band', () => {
  it('shows the compact debug band when data._dbg is set', async () => {
    const w = await mountGN('and', { _dbg: 'true', _dbg_title: 'out=true' })
    await flushPromises()
    const band = w.find('[data-testid="debug-band"]')
    expect(band.text()).toBe('true')
    expect(band.attributes('title')).toBe('out=true')
  })

  it('hides debug band when no _dbg', async () => {
    const w = await mountGN('and')
    await flushPromises()
    expect(w.find('[data-testid="debug-band"]').exists()).toBe(false)
  })
})

describe('GenericNode — gate node negate', () => {
  it('shows negate buttons for AND gate inputs', async () => {
    const w = await mountGN('and')
    await flushPromises()
    const negateBtns = w.findAll('.gn-port-negate')
    expect(negateBtns.length).toBeGreaterThanOrEqual(2)
  })

  it('calls updateNodeData when negate button is clicked', async () => {
    const w = await mountGN('and', { negate_in1: false })
    await flushPromises()
    const negateBtns = w.findAll('.gn-port-negate')
    await negateBtns[0].trigger('click')
    expect(updateNodeDataMock).toHaveBeenCalledWith('gn-1', expect.objectContaining({ negate_in1: true }))
  })

  it('does not show negate buttons for merge — its inputs are values, not booleans', async () => {
    const w = await mountGN('merge')
    await flushPromises()
    expect(w.findAll('.gn-port-negate').length).toBe(0)
  })
})

describe('GenericNode — delete', () => {
  it('calls removeNodes on delete button click', async () => {
    const w = await mountGN('and')
    await flushPromises()
    await w.find('.gn-del').trigger('click')
    expect(removeNodesMock).toHaveBeenCalledWith(['gn-1'])
  })
})

describe('GenericNode — hems_surplus', () => {
  const ids = (w, type) => w.findAll('.handle').filter(h => h.attributes('data-type') === type).map(h => h.attributes('data-id'))
  const DIAGNOSTICS = ['grid_power', 'surplus', 'budget', 'allocated', 'remaining', 'status', 'warning']

  it('shows the Überschussregelung label and, unconfigured, the single grid input plus the diagnostics', async () => {
    const w = await mountGN('hems_surplus')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Überschussregelung')
    expect(ids(w, 'target')).toEqual(['grid', 'enable', 'target', 'plant_ok'])
    expect(ids(w, 'source')).toEqual(DIAGNOSTICS)
    expect(w.find('.gn-summary').text()).toBe('0 Verbraucher')
  })

  it('exposes the meter inputs of the selected measurement mode', async () => {
    const split = await mountGN('hems_surplus', { grid_mode: 'split' })
    await flushPromises()
    expect(ids(split, 'target').slice(0, 2)).toEqual(['grid_import', 'grid_export'])
    const feedIn = await mountGN('hems_surplus', { grid_mode: 'feed_in_only' })
    await flushPromises()
    expect(ids(feedIn, 'target')[0]).toBe('feed_in')
    const unknown = await mountGN('hems_surplus', { grid_mode: 'bogus' })
    await flushPromises()
    expect(ids(unknown, 'target')[0]).toBe('grid')
  })

  it('adds a changed input per meter input only while the age check is active', async () => {
    const w = await mountGN('hems_surplus', { grid_mode: 'split', max_age_s: 120 })
    await flushPromises()
    expect(ids(w, 'target').slice(0, 4)).toEqual(['grid_import', 'grid_import_changed', 'grid_export', 'grid_export_changed'])
  })

  it('generates ports from the stable consumer ids, in list order', async () => {
    const consumers = [
      { id: 'boiler', name: 'Boiler', mode: 'onoff' },
      { id: 'car', name: 'Wallbox', mode: 'percent', power_source: 'input' },
      { id: 'wash', mode: 'trigger' },
    ]
    const w = await mountGN('hems_surplus', { consumers })
    await flushPromises()
    expect(ids(w, 'target')).toEqual([
      'grid', 'enable', 'target', 'plant_ok',
      'c_boiler_enable', 'c_boiler_power', 'c_car_enable', 'c_car_power', 'c_car_max_power', 'c_wash_enable', 'c_wash_reset',
    ])
    expect(ids(w, 'source')).toEqual(['c_boiler', 'c_boiler_status', 'c_car', 'c_car_status', 'c_wash', 'c_wash_status', ...DIAGNOSTICS])
    expect(w.find('.gn-summary').text()).toBe('3 Verbraucher')
    const right = w.findAll('.gn-port-right').map(p => p.text())
    expect(right).toContain('Wallbox')
    expect(right).toContain('Wallbox: Status')
    expect(right).toContain('Verbraucher 3')
  })

  it('builds the ports from the ids the engine normalises them to', async () => {
    const consumers = [
      { id: 'a-b', mode: 'onoff' },
      { id: 'ab', mode: 'bogus' },
      { mode: 'trigger' },
    ]
    const w = await mountGN('hems_surplus', { consumers })
    await flushPromises()
    expect(ids(w, 'source').slice(0, 6)).toEqual(['c_ab', 'c_ab_status', 'c_ab_', 'c_ab__status', 'c_n3', 'c_n3_status'])
    // an unknown mode is read as percent, so it gets the measured-power input
    expect(ids(w, 'target')).toContain('c_ab__power')
    expect(ids(w, 'target')).toContain('c_n3_reset')
  })

  it('counts only the consumers that get ports', async () => {
    const w = await mountGN('hems_surplus', { consumers: [null, { id: 'a', mode: 'onoff' }, 'x'] })
    await flushPromises()
    expect(w.find('.gn-summary').text()).toBe('1 Verbraucher')
  })

  it('labels a consumer with a blank name by its number, like the debug tab', async () => {
    const w = await mountGN('hems_surplus', { consumers: [{ id: 'a', name: '   ', mode: 'onoff' }] })
    await flushPromises()
    expect(w.findAll('.gn-port-right').map(p => p.text())).toContain('Verbraucher 1')
  })

  it('reordering the consumers reorders the ports but keeps their ids', async () => {
    const a = { id: 'a', name: 'A', mode: 'percent' }
    const b = { id: 'b', name: 'B', mode: 'percent' }
    const w = await mountGN('hems_surplus', { consumers: JSON.stringify([b, a]) })
    await flushPromises()
    expect(ids(w, 'source').slice(0, 4)).toEqual(['c_b', 'c_b_status', 'c_a', 'c_a_status'])
  })
})

describe('GenericNode — math_rules', () => {
  const ids = (w, type) => w.findAll('.handle').filter(h => h.attributes('data-type') === type).map(h => h.attributes('data-id'))

  it('shows two inputs, one result and the default rule when unconfigured', async () => {
    const w = await mountGN('math_rules')
    await flushPromises()
    expect(w.find('.gn-title').text()).toBe('Rechenregeln')
    expect(ids(w, 'target')).toEqual(['in1', 'in2'])
    expect(ids(w, 'source')).toEqual(['result'])
    expect(w.find('.gn-summary').text()).toBe('2 Eingänge · 1 Regeln')
  })

  it('generates one input per configured count, up to in20', async () => {
    const w = await mountGN('math_rules', { input_count: 20, rules: [{ expression: 'in1' }, { expression: 'x' }] })
    await flushPromises()
    expect(ids(w, 'target')).toHaveLength(20)
    expect(ids(w, 'target').at(-1)).toBe('in20')
    expect(w.find('.gn-summary').text()).toBe('20 Eingänge · 2 Regeln')
  })
})
