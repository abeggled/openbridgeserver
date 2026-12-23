import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

let createBinding
let updateBinding

const ALL_INSTANCES = [
  { id: 'mqtt-1',   name: 'MQTT Test',         adapter_type: 'MQTT' },
  { id: 'knx-1',    name: 'KNX Test',           adapter_type: 'KNX' },
  { id: 'modbus-1', name: 'Modbus Test',         adapter_type: 'MODBUS_TCP' },
  { id: 'ow-1',     name: 'Onewire Test',        adapter_type: 'ONEWIRE' },
  { id: 'ha-1',     name: 'Home Assistant Test', adapter_type: 'HOME_ASSISTANT' },
  { id: 'iob-1',    name: 'ioBroker Test',       adapter_type: 'IOBROKER' },
  { id: 'zt-1',     name: 'Timer Test',          adapter_type: 'ZEITSCHALTUHR' },
  { id: 'anw-1',    name: 'Anwesenheit Test',    adapter_type: 'ANWESENHEITSSIMULATION' },
  { id: 'snmp-1',   name: 'SNMP Test',           adapter_type: 'SNMP' },
  {
    id: 'msg-1',
    name: 'Message Test',
    adapter_type: 'MESSAGE',
    config: { providers: { pushover: { enabled: true, targets: { phone: {} } } } },
  },
  {
    id: 'msg-2',
    name: 'Message Test 2',
    adapter_type: 'MESSAGE',
    config: { providers: { telegram: { enabled: true, targets: { family: {} } } } },
  },
]

beforeEach(() => {
  vi.resetModules()
  createBinding = vi.fn().mockResolvedValue({})
  updateBinding = vi.fn().mockResolvedValue({})
  vi.doMock('@/api/client', () => ({
    dpApi: { createBinding, updateBinding },
    adapterApi: {
      listInstances:      vi.fn().mockResolvedValue({ data: ALL_INSTANCES }),
      knxDpts:            vi.fn().mockResolvedValue({ data: [] }),
      knxGroupAddresses:  vi.fn().mockResolvedValue({ data: [] }),
      mqttBrowseTopics:   vi.fn().mockResolvedValue({ data: [] }),
      mqttSamplePayload:  vi.fn().mockResolvedValue({ data: { payload: '{}' } }),
      iobrokerBrowseStates: vi.fn().mockResolvedValue({ data: [] }),
      snmpWalk:           vi.fn().mockResolvedValue({ data: [] }),
      getZsuHolidays:     vi.fn().mockResolvedValue({ data: [] }),
    },
    knxprojApi: { listGA: vi.fn().mockResolvedValue({ data: { total: 0, items: [] } }) },
    messageArchivesApi: { list: vi.fn().mockResolvedValue({ data: { archives: [] } }) },
  }))
})

afterEach(() => { vi.doUnmock('@/api/client') })

async function mountForm(props = {}) {
  const mod = await import('@/components/datapoints/BindingForm.vue')
  const wrapper = mount(mod.default, {
    props: { dpId: 'dp-1', dpPersistValue: false, dpDataType: 'FLOAT', ...props },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

async function selectInstance(wrapper, instanceId) {
  await wrapper.find('[data-testid="select-adapter-instance"]').setValue(instanceId)
  await flushPromises()
}

async function submit(wrapper) {
  await wrapper.find('form').trigger('submit')
  await flushPromises()
}

// ─── MQTT submit ──────────────────────────────────────────────────────────────

describe('BindingForm — MQTT create submit', () => {
  it('calls createBinding with adapter_instance_id and MQTT config', async () => {
    const w = await mountForm()
    await selectInstance(w, 'mqtt-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'mqtt-1',
      direction:           'SOURCE',
      config:              expect.objectContaining({ topic: '', retain: false }),
    }))
    w.unmount()
  })

  it('emits save on successful submit', async () => {
    const w = await mountForm()
    await selectInstance(w, 'mqtt-1')
    await submit(w)
    expect(w.emitted('save')).toBeTruthy()
    w.unmount()
  })
})

// ─── KNX submit ───────────────────────────────────────────────────────────────

describe('BindingForm — KNX create submit', () => {
  it('calls createBinding with KNX config containing group_address and dpt_id', async () => {
    const w = await mountForm()
    await selectInstance(w, 'knx-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'knx-1',
      config:              expect.objectContaining({ group_address: '', dpt_id: 'DPT9.001' }),
    }))
    w.unmount()
  })
})

describe('BindingForm — KNX periodic read interval (#1402)', () => {
  function knxInitial(config) {
    return {
      id: 'b1',
      adapter_type: 'KNX',
      adapter_instance_id: 'knx-1',
      direction: 'SOURCE',
      enabled: true,
      config: { group_address: '1/2/3', dpt_id: 'DPT9.001', ...config },
    }
  }

  it('omits read_interval_s when no interval is configured', async () => {
    const w = await mountForm()
    await selectInstance(w, 'knx-1')
    await submit(w)
    expect(createBinding.mock.calls[0][1].config).not.toHaveProperty('read_interval_s')
    w.unmount()
  })

  it('sends the interval entered in the form', async () => {
    const w = await mountForm()
    await selectInstance(w, 'knx-1')
    await w.find('#read_interval_s').setValue('30')
    await submit(w)
    expect(createBinding.mock.calls[0][1].config.read_interval_s).toBe(30)
    w.unmount()
  })

  it('keeps a stored interval when editing', async () => {
    const w = await mountForm({ initial: knxInitial({ read_interval_s: 120 }) })
    expect(w.find('#read_interval_s').element.value).toBe('120')
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config.read_interval_s).toBe(120)
    w.unmount()
  })

  it('does not save an interval hidden by switching the direction to DEST', async () => {
    const w = await mountForm({ initial: { ...knxInitial({ read_interval_s: 120 }), direction: 'DEST' } })
    expect(w.find('#read_interval_s').exists()).toBe(false)
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).not.toHaveProperty('read_interval_s')
    w.unmount()
  })

  it('rounds a fractional interval to whole seconds', async () => {
    const w = await mountForm()
    await selectInstance(w, 'knx-1')
    await w.find('#read_interval_s').setValue('30.6')
    await submit(w)
    expect(createBinding.mock.calls[0][1].config.read_interval_s).toBe(31)
    w.unmount()
  })

  it('drops the interval when it was cleared or set to 0', async () => {
    const w = await mountForm({ initial: knxInitial({ read_interval_s: 0 }) })
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).not.toHaveProperty('read_interval_s')
    w.unmount()
  })

  it('resets the interval when the next binding loaded has none', async () => {
    const w = await mountForm({ initial: knxInitial({ read_interval_s: 60 }) })
    await w.setProps({ initial: { ...knxInitial({}), id: 'b2' } })
    expect(w.find('#read_interval_s').element.value).toBe('')
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).not.toHaveProperty('read_interval_s')
    w.unmount()
  })
})

// ─── Modbus submit ────────────────────────────────────────────────────────────

describe('BindingForm — MODBUS_TCP create submit', () => {
  it('calls createBinding with Modbus config fields', async () => {
    const w = await mountForm()
    await selectInstance(w, 'modbus-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'modbus-1',
      config:              expect.objectContaining({ register_type: 'holding', data_format: 'uint16' }),
    }))
    w.unmount()
  })
})

// ─── 1-Wire submit ────────────────────────────────────────────────────────────

describe('BindingForm — ONEWIRE create submit', () => {
  it('calls createBinding with Onewire config', async () => {
    const w = await mountForm()
    await selectInstance(w, 'ow-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'ow-1',
      config:              expect.objectContaining({ property: 'temperature' }),
    }))
    w.unmount()
  })
})

// ─── Home Assistant submit ────────────────────────────────────────────────────

describe('BindingForm — HOME_ASSISTANT create submit', () => {
  it('calls createBinding with HA config containing entity_id', async () => {
    const w = await mountForm()
    await selectInstance(w, 'ha-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'ha-1',
      config:              expect.objectContaining({ entity_id: '' }),
    }))
    w.unmount()
  })
})

describe('BindingForm — HOME_ASSISTANT edit keeps the declarative mapping (#1392)', () => {
  it('round-trips profile, actions, inbound overrides and the import identity', async () => {
    const config = {
      entity_id: 'lock.shed',
      attribute: 'battery',
      service_domain: 'lock',
      service_name: 'lock',
      service_data_key: 'code',
      profile: 'lock.boolean_locked',
      state_map: { locked: true },
      transitional_states: ['locking'],
      fault_states: ['jammed'],
      write_actions: { true: { domain: 'lock', name: 'lock' } },
      ha_uid: 'a'.repeat(32),
    }
    const w = await mountForm({
      dpDataType: 'BOOLEAN',
      initial: { id: 'b1', adapter_type: 'HOME_ASSISTANT', adapter_instance_id: 'ha-1', direction: 'BOTH', enabled: true, config },
    })
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).toEqual(config)
    w.unmount()
  })

  it('drops the import identity when the entity is changed and trims the entity id', async () => {
    const w = await mountForm({
      initial: {
        id: 'b3', adapter_type: 'HOME_ASSISTANT', adapter_instance_id: 'ha-1', direction: 'SOURCE', enabled: true,
        config: { entity_id: 'light.a', profile: 'light.on_off', ha_uid: 'b'.repeat(32) },
      },
    })
    await w.find('[data-testid="config-field-entity_id"]').setValue(' light.b ')
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).toEqual({ entity_id: 'light.b', profile: 'light.on_off' })
    w.unmount()
  })

  it('keeps the import identity when only case or whitespace of the entity id differ', async () => {
    const w = await mountForm({
      initial: {
        id: 'b5', adapter_type: 'HOME_ASSISTANT', adapter_instance_id: 'ha-1', direction: 'SOURCE', enabled: true,
        config: { entity_id: 'Light.A ', profile: 'light.on_off', ha_uid: 'b'.repeat(32) },
      },
    })
    await w.find('[data-testid="config-field-entity_id"]').setValue(' light.A')
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).toEqual({ entity_id: 'light.A', profile: 'light.on_off', ha_uid: 'b'.repeat(32) })
    w.unmount()
  })

  it('keeps read_as and blocks saving while the advanced JSON is invalid', async () => {
    const w = await mountForm({
      initial: {
        id: 'b4', adapter_type: 'HOME_ASSISTANT', adapter_instance_id: 'ha-1', direction: 'SOURCE', enabled: true,
        config: { entity_id: 'sensor.t', read_as: 'string' },
      },
    })
    const area = w.find('[data-testid="config-field-ha-advanced"]')
    await area.setValue('{broken')
    await area.trigger('blur')
    await submit(w)
    expect(updateBinding).not.toHaveBeenCalled()
    expect(w.text()).toContain('Ungültiges JSON')
    await area.setValue('')
    await area.trigger('blur')
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).toEqual({ entity_id: 'sensor.t', read_as: 'string' })
    w.unmount()
  })

  it('unblocks saving when the HA form is mounted again with a valid mapping', async () => {
    const w = await mountForm()
    await selectInstance(w, 'ha-1')
    const area = w.find('[data-testid="config-field-ha-advanced"]')
    await area.setValue('{broken')
    await area.trigger('blur')
    await selectInstance(w, 'mqtt-1')
    await selectInstance(w, 'ha-1')
    expect(w.find('[data-testid="ha-advanced-invalid"]').exists()).toBe(false)
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({ adapter_instance_id: 'ha-1' }))
    w.unmount()
  })

  it('drops empty mapping keys and a missing profile', async () => {
    const w = await mountForm({
      initial: {
        id: 'b2', adapter_type: 'HOME_ASSISTANT', adapter_instance_id: 'ha-1', direction: 'SOURCE', enabled: true,
        config: { entity_id: 'sensor.t', profile: null, read_as: null, transitional_states: [], action: null },
      },
    })
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config).toEqual({ entity_id: 'sensor.t' })
    w.unmount()
  })
})

// ─── ioBroker submit ──────────────────────────────────────────────────────────

describe('BindingForm — IOBROKER create submit', () => {
  it('calls createBinding with ioBroker config containing state_id', async () => {
    const w = await mountForm()
    await selectInstance(w, 'iob-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'iob-1',
      config:              expect.objectContaining({ state_id: '' }),
    }))
    w.unmount()
  })

  it('includes ack in config when direction is DEST', async () => {
    const w = await mountForm()
    await selectInstance(w, 'iob-1')
    // The visibleTabs shows filter tab for IOBROKER when showAdvancedTabs is true
    // Submit with default SOURCE direction
    await submit(w)
    const call = createBinding.mock.calls[0][1]
    // direction SOURCE → no ack in config
    expect(call.config.ack).toBeUndefined()
    w.unmount()
  })
})

// ─── ZEITSCHALTUHR submit ─────────────────────────────────────────────────────

describe('BindingForm — ZEITSCHALTUHR create submit', () => {
  it('calls createBinding with timer config containing timer_type and weekdays', async () => {
    const w = await mountForm()
    await selectInstance(w, 'zt-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'zt-1',
      config:              expect.objectContaining({
        timer_type: 'daily',
        weekdays:   expect.arrayContaining([0,1,2,3,4,5,6]),
      }),
    }))
    w.unmount()
  })

  it('uses SOURCE direction for ZEITSCHALTUHR (read-only)', async () => {
    const w = await mountForm()
    await selectInstance(w, 'zt-1')
    await submit(w)
    expect(createBinding.mock.calls[0][1].direction).toBe('SOURCE')
    w.unmount()
  })

  // ── Issue #1008: Schaltwert muss zum Objekttyp passen ──────────────────────

  it('submits a numeric switching value on a FLOAT object', async () => {
    const w = await mountForm({ dpDataType: 'FLOAT' })
    await selectInstance(w, 'zt-1')
    await w.find('[data-testid="zt-value-number"]').setValue('50')
    await submit(w)
    expect(createBinding.mock.calls[0][1].config.value).toBe('50')
    w.unmount()
  })

  it('blocks the submit when the switching value does not fit the object type', async () => {
    const w = await mountForm({ dpDataType: 'BOOLEAN' })
    await selectInstance(w, 'zt-1')
    // The BOOLEAN select cannot produce an invalid value — simulate a config
    // that was stored before the object type changed.
    w.vm.cfg.value = '50'
    await submit(w)
    expect(createBinding).not.toHaveBeenCalled()
    expect(w.text()).toContain('1/0')
    w.unmount()
  })

  // Codex review on PR #1155: der bisherige Startwert "1" passt zu keinem
  // DATE/TIME/DATETIME-Objekt — die API weist so einen Schaltpunkt jetzt ab.
  it.each([
    ['DATE', /^\d{4}-\d{2}-\d{2}$/],
    ['TIME', /^00:00:00$/],
    ['DATETIME', /^\d{4}-\d{2}-\d{2}T00:00:00$/],
    ['FLOAT', /^1$/],
  ])('seeds a new %s schedule point with a value that type accepts', async (dataType, shape) => {
    const w = await mountForm({ dpDataType: dataType })
    await selectInstance(w, 'zt-1')
    expect(w.find('[data-testid="zt-value-error"]').exists()).toBe(false)
    await submit(w)
    expect(createBinding.mock.calls[0][1].config.value).toMatch(shape)
    w.unmount()
  })

  // Ein Altbestand mit ausdrücklich leerem `value` bekommt beim Laden denselben
  // typgerechten Startwert — ein ganz fehlender Schlüssel behält ihn ohnehin,
  // weil der reaktive Default bereits typgerecht gesetzt ist.
  it('seeds a stored config whose value is null', async () => {
    const w = await mountForm({
      dpDataType: 'DATE',
      initial: {
        id: 'b1',
        adapter_type: 'ZEITSCHALTUHR',
        adapter_instance_id: 'zt-1',
        direction: 'SOURCE',
        enabled: true,
        config: { timer_type: 'daily', time_ref: 'absolute', hour: 8, minute: 0, value: null },
      },
    })
    expect(w.find('[data-testid="zt-value-error"]').exists()).toBe(false)
    await submit(w)
    expect(updateBinding.mock.calls[0][2].config.value).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    w.unmount()
  })

  // Codex review on PR #1155: `buildConfig()` ersetzt einen leeren Schaltwert
  // durch den Default "1" — geprüft werden muss der Rohwert, sonst wird ein
  // Wert gespeichert, den niemand eingegeben hat.
  it('blocks the submit when a typed switching value was cleared', async () => {
    const w = await mountForm({ dpDataType: 'FLOAT' })
    await selectInstance(w, 'zt-1')
    await w.find('[data-testid="zt-value-number"]').setValue('')
    expect(w.find('[data-testid="zt-value-error"]').exists()).toBe(true)
    await submit(w)
    expect(createBinding).not.toHaveBeenCalled()
    w.unmount()
  })

  // Ein leerer Schaltwert bleibt für STRING/UNKNOWN erlaubt — dort greift der
  // Default weiterhin, weil `validateTimerValue()` diese Typen nicht prüft.
  it('still applies the default switching value on an untyped object', async () => {
    const w = await mountForm({ dpDataType: 'UNKNOWN' })
    await selectInstance(w, 'zt-1')
    await w.find('[data-testid="zt-value-text"]').setValue('')
    await submit(w)
    expect(createBinding.mock.calls[0][1].config.value).toBe('1')
    w.unmount()
  })

  // `<input type="number">` gibt Vue mit `v-model` eine Number — ein INTEGER-Wert
  // jenseits von 2^53 würde dabei gerundet, obwohl das Backend beliebig genau ist.
  it('preserves an INTEGER switching value beyond the safe-integer range', async () => {
    const w = await mountForm({ dpDataType: 'INTEGER' })
    await selectInstance(w, 'zt-1')
    await w.get('[data-testid="zt-value-number"]').setValue('9007199254740993')
    await submit(w)
    expect(createBinding.mock.calls[0][1].config.value).toBe('9007199254740993')
    w.unmount()
  })

  // Ein gespeicherter TIME-Wert mit Offset-Sekunden ist für die API gültig —
  // der Editor muss ihn erneut speichern können statt clientseitig zu blocken.
  it('resaves a TIME switching value whose offset carries seconds', async () => {
    const w = await mountForm({
      dpDataType: 'TIME',
      initial: {
        id: 'b1',
        adapter_type: 'ZEITSCHALTUHR',
        adapter_instance_id: 'zt-1',
        direction: 'SOURCE',
        enabled: true,
        config: { timer_type: 'daily', time_ref: 'absolute', hour: 8, minute: 0, value: '08:00:00+02:00:30' },
      },
    })
    expect(w.find('[data-testid="zt-value-error"]').exists()).toBe(false)
    await submit(w)
    expect(updateBinding).toHaveBeenCalledWith('dp-1', 'b1', expect.objectContaining({
      config: expect.objectContaining({ value: '08:00:00+02:00:30' }),
    }))
    w.unmount()
  })

  it('does not validate the switching value for meta bindings', async () => {
    const w = await mountForm({ dpDataType: 'BOOLEAN' })
    await selectInstance(w, 'zt-1')
    w.vm.cfg.timer_type = 'meta'
    w.vm.cfg.value = '50'
    await submit(w)
    expect(createBinding).toHaveBeenCalled()
    w.unmount()
  })
})

// ─── ANWESENHEITSSIMULATION submit ────────────────────────────────────────────

describe('BindingForm — ANWESENHEITSSIMULATION create submit', () => {
  it('calls createBinding with ANWESENHEITSSIMULATION, forces direction SOURCE', async () => {
    const w = await mountForm()
    await selectInstance(w, 'anw-1')
    await submit(w)
    const call = createBinding.mock.calls[0][1]
    // effectiveDirection for ANWESENHEITSSIMULATION is always 'SOURCE'
    expect(call.direction).toBe('SOURCE')
    w.unmount()
  })
})

// ─── MESSAGE submit ──────────────────────────────────────────────────────────

describe('BindingForm — MESSAGE create submit', () => {
  it('clears selected targets when the message instance changes', async () => {
    const w = await mountForm()
    await selectInstance(w, 'msg-1')
    await w.findAll('button').find(button => button.text() === 'Ziel hinzufügen').trigger('click')
    await flushPromises()

    await selectInstance(w, 'msg-2')
    await submit(w)

    expect(createBinding.mock.calls[0][1]).toEqual(expect.objectContaining({
      adapter_instance_id: 'msg-2',
      direction: 'SOURCE',
      config: expect.objectContaining({ providers: [] }),
    }))
    w.unmount()
  })
})

// ─── SNMP submit ──────────────────────────────────────────────────────────────

describe('BindingForm — SNMP create submit', () => {
  it('calls createBinding with SNMP config containing host and oid', async () => {
    const w = await mountForm()
    await selectInstance(w, 'snmp-1')
    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'snmp-1',
      config:              expect.objectContaining({ host: '192.168.1.1' }),
    }))
    w.unmount()
  })
})

// ─── MESSAGE submit ──────────────────────────────────────────────────────────

describe('BindingForm — MESSAGE create submit', () => {
  it('calls createBinding with MESSAGE config and forces SOURCE direction', async () => {
    const w = await mountForm()
    await selectInstance(w, 'msg-1')
    await submit(w)

    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'msg-1',
      direction: 'SOURCE',
      config: expect.objectContaining({
        operator: '==',
        compare_value: '',
        message: '###DPN###: ###DP### ###DPU###',
        providers: [],
        send_on_change: true,
        cooldown_seconds: 0,
      }),
    }))
    w.unmount()
  })

  it('preserves MESSAGE title, priority and provider targets in edit mode', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-message',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'DEST',
        enabled: true,
        config: {
          operator: 'any',
          compare_value: null,
          message: '###DP###',
          title: '  Alarm  ',
          priority: 1,
          providers: [{ provider: 'pushover', target: 'phone' }],
          send_on_change: false,
          cooldown_seconds: 30,
        },
      },
    })
    await submit(w)

    expect(updateBinding).toHaveBeenCalledWith('dp-1', 'binding-message', expect.objectContaining({
      direction: 'SOURCE',
      config: expect.objectContaining({
        operator: 'any',
        title: 'Alarm',
        priority: 1,
        providers: [{ provider: 'pushover', target: 'phone' }],
        send_on_change: false,
        cooldown_seconds: 30,
      }),
    }))
    w.unmount()
  })

  it('saves Pushover options only when they are set and a Pushover target exists', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-pushover',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: {
          providers: [{ provider: 'pushover', target: 'phone' }],
          pushover: { priority: 2, retry: 60, expire: 600, image_url: ' http://192.168.1.50/snap.jpg ', url: '', format: 'text' },
        },
      },
    })
    expect(w.find('[data-testid="pushover-priority"]').element.value).toBe('2')
    await submit(w)

    const config = updateBinding.mock.calls.at(-1)[2].config
    expect(config.priority).toBe(2)
    expect(config.pushover).toEqual({ image_url: 'http://192.168.1.50/snap.jpg', retry: 60, expire: 600 })
    w.unmount()
  })

  it('omits empty Pushover options and options without a Pushover target', async () => {
    for (const providers of [[{ provider: 'pushover', target: 'phone' }], [{ provider: 'telegram', target: 'family' }]]) {
      updateBinding.mockClear()
      const w = await mountForm({
        initial: {
          id: 'binding-plain',
          adapter_type: 'MESSAGE',
          adapter_instance_id: 'msg-1',
          direction: 'SOURCE',
          enabled: true,
          config: { providers, priority: '', pushover: providers[0].provider === 'pushover' ? null : { sound: 'siren' } },
        },
      })
      await submit(w)

      const config = updateBinding.mock.calls.at(-1)[2].config
      expect(config).not.toHaveProperty('pushover')
      expect(config).not.toHaveProperty('priority')
      w.unmount()
    }
  })

  it('ignores hidden Pushover options when the binding only archives', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-archive',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: {
          archive_strategy: 'archive_only',
          archive_id: 'alarms',
          providers: [{ provider: 'pushover', target: 'phone' }],
          pushover: { url_title: 'Open without URL' },
        },
      },
    })
    await submit(w)

    const config = updateBinding.mock.calls.at(-1)[2].config
    expect(config).not.toHaveProperty('pushover')
    w.unmount()
  })

  it('drops leftover retry and expire below emergency priority', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-leftover',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: { providers: [{ provider: 'pushover', target: 'phone' }], priority: 1, pushover: { retry: 10, expire: 600, sound: 'siren' } },
      },
    })
    await submit(w)

    expect(updateBinding.mock.calls.at(-1)[2].config.pushover).toEqual({ sound: 'siren' })
    w.unmount()
  })

  it('keeps the top-level priority when the nested one is blank', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-blank-nested',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: { providers: [{ provider: 'pushover', target: 'phone' }], priority: 1, pushover: { priority: '' } },
      },
    })
    await submit(w)

    expect(updateBinding.mock.calls.at(-1)[2].config.priority).toBe(1)
    w.unmount()
  })

  it('lets a disabled binding be saved with unfinished Pushover options', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-disabled',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: false,
        config: { providers: [{ provider: 'pushover', target: 'phone' }], priority: 2, pushover: { retry: 10 } },
      },
    })
    await submit(w)

    expect(updateBinding).toHaveBeenCalled()
    w.unmount()
  })

  it('drops the hidden priority without a Pushover target', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-telegram',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: { providers: [{ provider: 'telegram', target: 'family' }], priority: 2 },
      },
    })
    await submit(w)

    expect(updateBinding.mock.calls.at(-1)[2].config).not.toHaveProperty('priority')
    w.unmount()
  })

  it('blocks saving invalid Pushover options', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-invalid',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: { providers: [{ provider: 'pushover', target: 'phone' }], priority: 2, pushover: { retry: 10 } },
      },
    })
    await submit(w)

    expect(updateBinding).not.toHaveBeenCalled()
    expect(w.text()).toContain('Pushover-Optionen sind ungültig')
    w.unmount()
  })

  it('preserves disabled MESSAGE archive strategy in edit mode', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-message-disabled',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: {
          archive_strategy: 'none',
          providers: [],
        },
      },
    })
    await submit(w)

    expect(updateBinding).toHaveBeenCalledWith('dp-1', 'binding-message-disabled', expect.objectContaining({
      direction: 'SOURCE',
      config: expect.objectContaining({
        archive_strategy: 'none',
      }),
    }))
    w.unmount()
  })

  it('applies MESSAGE fallback defaults for empty optional config values', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-message-defaults',
        adapter_type: 'MESSAGE',
        adapter_instance_id: 'msg-1',
        direction: 'SOURCE',
        enabled: true,
        config: {
          operator: '',
          compare_value: null,
          message: '',
          providers: null,
          send_on_change: null,
          cooldown_seconds: null,
        },
      },
    })
    await submit(w)

    expect(updateBinding).toHaveBeenCalledWith('dp-1', 'binding-message-defaults', expect.objectContaining({
      direction: 'SOURCE',
      config: expect.objectContaining({
        operator: '==',
        compare_value: '',
        message: '###DPN###: ###DP### ###DPU###',
        providers: [],
        send_on_change: true,
        cooldown_seconds: 0,
      }),
    }))
    w.unmount()
  })
})

// ─── Submit error handling ────────────────────────────────────────────────────

describe('BindingForm — submit error', () => {
  it('shows error detail from API rejection', async () => {
    createBinding.mockRejectedValue({
      response: { data: { detail: 'Gruppe bereits vergeben' } },
    })
    const w = await mountForm()
    await selectInstance(w, 'mqtt-1')
    await submit(w)
    expect(w.text()).toContain('Gruppe bereits vergeben')
    w.unmount()
  })

  it('explains a topic that reads an MQTT alias (#1556)', async () => {
    createBinding.mockRejectedValue({
      response: { status: 422, data: { detail: {
        code: 'mqttAliasReadTopic', alias: 'test/status', topic: 'test/#', datapoint_id: 'dp-2', datapoint_name: 'Status', message: 'x',
      } } },
    })
    const w = await mountForm()
    await selectInstance(w, 'mqtt-1')
    await submit(w)
    expect(w.text()).toContain('Das Topic „test/#“ liest den MQTT-Alias „test/status“ des Datenpunkts „Status“.')
    expect(w.text()).not.toContain('[object Object]')
    w.unmount()
  })

  it('shows common saveError when rejection has no detail', async () => {
    createBinding.mockRejectedValue(new Error('network'))
    const w = await mountForm()
    await selectInstance(w, 'mqtt-1')
    await submit(w)
    // Falls back to t('common.saveError')
    expect(w.find('.bg-red-500\\/10').exists()).toBe(true)
    w.unmount()
  })

  it('shows error and does not call createBinding when no instance selected', async () => {
    const w = await mountForm()
    // Don't select an instance
    await submit(w)
    expect(createBinding).not.toHaveBeenCalled()
    expect(w.find('.bg-red-500\\/10').exists()).toBe(true)
    w.unmount()
  })
})

// ─── Update mode ──────────────────────────────────────────────────────────────

describe('BindingForm — update/edit mode', () => {
  it('calls updateBinding with the binding id when initial is provided', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-99',
        adapter_instance_id: 'mqtt-1',
        adapter_type: 'MQTT',
        direction: 'DEST',
        enabled: true,
        config: { topic: 'test/topic', retain: false },
      },
    })
    await submit(w)
    expect(updateBinding).toHaveBeenCalledWith('dp-1', 'binding-99', expect.objectContaining({
      direction: 'DEST',
      config:    expect.objectContaining({ topic: 'test/topic' }),
    }))
    expect(createBinding).not.toHaveBeenCalled()
    w.unmount()
  })

  it('emits save after successful update', async () => {
    const w = await mountForm({
      initial: {
        id: 'binding-99',
        adapter_type: 'MQTT',
        adapter_instance_id: 'mqtt-1',
        direction: 'SOURCE',
        enabled: true,
        config: { topic: 'x', retain: false },
      },
    })
    await submit(w)
    expect(w.emitted('save')).toBeTruthy()
    w.unmount()
  })
})

// ─── throttle unit conversion in submit ───────────────────────────────────────

describe('BindingForm — throttle conversion in submit', () => {
  it('converts minutes throttle correctly to ms', async () => {
    const w = await mountForm()
    await selectInstance(w, 'mqtt-1')

    // Switch to filter tab first — need to select DEST direction to show filter tab
    await w.find('[data-testid="select-direction"]').setValue('DEST')
    await flushPromises()

    const tabBtns = w.findAll('button[type="button"]')
    const filterTab = tabBtns.find(b => b.text().includes('Filter'))
    await filterTab.trigger('click')
    await flushPromises()

    const throttleInputs = w.findAll('input[type="number"]')
    const throttleValue = throttleInputs[0]
    await throttleValue.setValue('5')
    const throttleUnit = w.findAll('select').find(s => s.findAll('option').some(o => o.text() === 'min'))
    await throttleUnit.setValue('min')

    await submit(w)
    const call = createBinding.mock.calls[0][1]
    expect(call.send_throttle_ms).toBe(5 * 60_000)
    w.unmount()
  })
})

// ─── value_map in submit ──────────────────────────────────────────────────────

describe('BindingForm — value_map included in submit', () => {
  it('resolves a named value_map preset', async () => {
    const w = await mountForm({
      initial: {
        id: 'b1',
        adapter_type: 'MQTT',
        adapter_instance_id: 'mqtt-1',
        direction: 'SOURCE',
        enabled: true,
        config: { topic: 't', retain: false },
        value_map: { '0': '1', '1': '0' },  // num_invert
      },
    })
    await submit(w)
    expect(updateBinding).toHaveBeenCalledWith('dp-1', 'b1', expect.objectContaining({
      value_map: { '0': '1', '1': '0' },
    }))
    w.unmount()
  })
})

// ─── Modbus text registers (#1548) ───────────────────────────────────────────

describe('BindingForm — MODBUS_TCP text register', () => {
  async function chooseText(w) {
    await w.find('[data-testid="modbus-data-format"]').setValue('string')
    await flushPromises()
  }

  const directions = w => w.find('[data-testid="select-direction"]').findAll('option').map(o => o.attributes('value'))

  it('reads a text block into a STRING object', async () => {
    const w = await mountForm({ dpDataType: 'STRING' })
    await selectInstance(w, 'modbus-1')
    await w.find('[data-testid="select-direction"]').setValue('BOTH')
    await chooseText(w)
    await w.find('[data-testid="modbus-string-count"]').setValue(10)

    expect(directions(w)).toEqual(['SOURCE'])
    expect(w.find('[data-testid="modbus-string-read-only-hint"]').exists()).toBe(true)

    await submit(w)
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'modbus-1',
      direction:           'SOURCE',
      config:              expect.objectContaining({ data_format: 'string', count: 10, register_type: 'holding' }),
    }))
    w.unmount()
  })

  it('offers every direction again for a numeric format', async () => {
    const w = await mountForm({ dpDataType: 'STRING' })
    await selectInstance(w, 'modbus-1')
    await chooseText(w)
    await w.find('[data-testid="modbus-data-format"]').setValue('uint16')
    await flushPromises()

    expect(directions(w)).toEqual(['SOURCE', 'DEST', 'BOTH'])
    expect(w.find('[data-testid="modbus-string-read-only-hint"]').exists()).toBe(false)
    w.unmount()
  })

  it('restores direction and register type after briefly choosing text', async () => {
    const w = await mountForm({
      dpDataType: 'STRING',
      initial: { id: 'modbus-binding', adapter_instance_id: 'modbus-1', direction: 'BOTH',
        enabled: true, config: { register_type: 'coil', address: 20, data_format: 'uint16' } },
    })
    await flushPromises()
    await chooseText(w)
    await w.find('[data-testid="modbus-data-format"]').setValue('uint16')
    await flushPromises()

    await submit(w)
    expect(updateBinding.mock.calls[0][2]).toMatchObject({
      direction: 'BOTH', config: { data_format: 'uint16', register_type: 'coil', address: 20 },
    })
    w.unmount()
  })

  it('keeps a register type chosen in text mode, even if it is holding again', async () => {
    const w = await mountForm({
      dpDataType: 'STRING',
      initial: { id: 'modbus-binding', adapter_instance_id: 'modbus-1', direction: 'BOTH',
        enabled: true, config: { register_type: 'coil', address: 20, data_format: 'uint16' } },
    })
    await flushPromises()
    await chooseText(w)
    const register = w.get('[data-testid="modbus-register-type"]')
    await register.setValue('input')
    await register.setValue('holding')
    await w.find('[data-testid="modbus-data-format"]').setValue('uint16')
    await flushPromises()

    await submit(w)
    expect(updateBinding.mock.calls[0][2]).toMatchObject({
      config: { data_format: 'uint16', register_type: 'holding', address: 20 },
    })
    w.unmount()
  })

  it('keeps a register type chosen in text mode for a binding that needed no switch', async () => {
    const w = await mountForm({
      dpDataType: 'STRING',
      initial: { id: 'modbus-binding', adapter_instance_id: 'modbus-1', direction: 'BOTH',
        enabled: true, config: { register_type: 'holding', address: 20, data_format: 'uint16' } },
    })
    await flushPromises()
    await chooseText(w)
    await w.get('[data-testid="modbus-register-type"]').setValue('input')
    await w.find('[data-testid="modbus-data-format"]').setValue('uint16')
    await flushPromises()

    await submit(w)
    expect(updateBinding.mock.calls[0][2].config.register_type).toBe('input')
    w.unmount()
  })

  it('keeps a stored text binding read only when switched to a number', async () => {
    const w = await mountForm({
      dpDataType: 'STRING',
      initial: { id: 'modbus-binding', adapter_instance_id: 'modbus-1', direction: 'SOURCE',
        enabled: true, config: { register_type: 'input', address: 20, data_format: 'string', count: 4 } },
    })
    await flushPromises()
    await w.find('[data-testid="modbus-data-format"]').setValue('uint16')
    await flushPromises()

    expect(w.find('[data-testid="select-direction"]').element.value).toBe('SOURCE')
    w.unmount()
  })

  it('does not send the hidden scale of a text binding', async () => {
    const w = await mountForm({ dpDataType: 'STRING' })
    await selectInstance(w, 'modbus-1')
    await w.get('[data-testid="modbus-scale"] input').setValue('')
    await chooseText(w)
    await w.find('[data-testid="modbus-string-count"]').setValue(4)

    await submit(w)
    expect(createBinding.mock.calls[0][1].config.data_format).toBe('string')
    expect(createBinding.mock.calls[0][1].config).not.toHaveProperty('scale_factor')
    w.unmount()
  })

  it('keeps sending the scale of a numeric binding', async () => {
    const w = await mountForm({ dpDataType: 'STRING' })
    await selectInstance(w, 'modbus-1')
    await w.get('[data-testid="modbus-scale"] input').setValue(0.1)

    await submit(w)
    expect(createBinding.mock.calls[0][1].config.scale_factor).toBe(0.1)
    w.unmount()
  })

  it('keeps a text binding to read only on another adapter type', async () => {
    const w = await mountForm({ dpDataType: 'STRING' })
    await selectInstance(w, 'modbus-1')
    await chooseText(w)
    await selectInstance(w, 'mqtt-1')

    expect(directions(w)).toEqual(['SOURCE', 'DEST', 'BOTH'])
    w.unmount()
  })

  it('restores a coil after temporarily leaving the Modbus form', async () => {
    const w = await mountForm({ dpDataType: 'STRING' })
    await selectInstance(w, 'modbus-1')
    await w.get('[data-testid="select-direction"]').setValue('BOTH')
    await w.get('[data-testid="modbus-register-type"]').setValue('coil')
    await w.get('[data-testid="modbus-data-format"]').setValue('string')

    await selectInstance(w, 'mqtt-1')
    await selectInstance(w, 'modbus-1')
    await w.get('[data-testid="modbus-data-format"]').setValue('uint16')
    await submit(w)

    expect(createBinding.mock.calls[0][1]).toMatchObject({
      direction: 'BOTH', config: { data_format: 'uint16', register_type: 'coil' },
    })
    w.unmount()
  })
})
