import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

// ─── Stubs ───────────────────────────────────────────────────────────────────

const STUBS = {
  SchemaForm:                        { template: '<div class="schema-form" />' },
  KnxConfigForm:                     { template: '<div class="knx-form" />' },
  AnwesenheitConfigForm:             { template: '<div class="anwesenheit-form" />' },
  ZeitschaltuhrCustomHolidaysEditor: {
    template: '<button data-testid="edit-holidays" @click="$emit(\'update:modelValue\', [\'2027-01-01\'])" />',
    props: ['modelValue'],
    emits: ['update:modelValue'],
  },
  AnwesenheitDatapointSelector:      { template: '<div />' },
  Spinner:  { template: '<span class="spinner" />' },
  Badge:    { template: '<span class="badge"><slot /></span>' },
  Modal: {
    template: '<div v-if="modelValue" class="modal"><slot /></div>',
    props: ['modelValue', 'title', 'maxWidth', 'resizable'],
    emits: ['update:modelValue'],
  },
  ConfirmDialog: {
    template: '<div v-if="modelValue"><button data-testid="confirm-btn" @click="$emit(\'confirm\')" /></div>',
    props: { modelValue: Boolean, title: String, message: String, confirmLabel: String },
    emits: ['confirm', 'update:modelValue'],
  },
}

// ─── Helpers ─────────────────────────────────────────────────────────────────

function makeInstance(overrides = {}) {
  return {
    id: 1,
    adapter_type: 'KNX',
    name: 'KNX Main',
    running: true,
    connected: true,
    severity: 'ok',
    registered: true,
    bindings: 5,
    config: { host: '192.168.1.1' },
    enabled: true,
    status_detail: '',
    status_detail_code: null,
    status_detail_params: {},
    ...overrides,
  }
}

let adapterApiMock

beforeEach(() => {
  vi.resetModules()
  vi.useFakeTimers()
  adapterApiMock = {
    listInstances:         vi.fn().mockResolvedValue({ data: [] }),
    list:                  vi.fn().mockResolvedValue({ data: [] }),
    schema:                vi.fn().mockResolvedValue({ data: { type: 'object', properties: {} } }),
    createInstance:        vi.fn().mockResolvedValue({ data: makeInstance({ id: 99 }) }),
    updateInstance:        vi.fn().mockResolvedValue({ data: makeInstance() }),
    deleteInstance:        vi.fn().mockResolvedValue({}),
    testInstance:          vi.fn().mockResolvedValue({ data: { success: true, detail: 'Connected!' } }),
    restartInstance:       vi.fn().mockResolvedValue({ data: makeInstance() }),
    migrateBindings:       vi.fn().mockResolvedValue({ data: { migrated: 3, skipped: 0 } }),
    anwesenheitHealth:     vi.fn().mockRejectedValue(new Error('n/a')),
    iobrokerImportPreview: vi.fn(),
    iobrokerImport:        vi.fn(),
  }
  vi.doMock('@/api/client', () => ({
    adapterApi:    adapterApiMock,
    authApi:       { login: vi.fn(), me: vi.fn() },
    knxKeyfileApi: {},
    searchApi:     { search: vi.fn().mockResolvedValue({ data: { items: [], total: 0, pages: 0 } }) },
    settingsApi:   { get: vi.fn().mockResolvedValue({ data: {} }) },
    navLinksApi:   { list: vi.fn().mockResolvedValue({ data: [] }) },
    dpApi: {},
    systemApi: {},
  }))
})

afterEach(() => {
  vi.useRealTimers()
  vi.doUnmock('@/api/client')
})

async function mountAdapters({ instances = [], types = [], username = 'admin' } = {}) {
  adapterApiMock.listInstances.mockResolvedValue({ data: instances })
  adapterApiMock.list.mockResolvedValue({
    data: types.map(t => ({ adapter_type: t, hidden: false })),
  })

  const pinia = createPinia()
  setActivePinia(pinia)

  const { useAuthStore } = await import('@/stores/auth')
  useAuthStore().user = { username, is_admin: username !== 'demo' }

  const { default: AdaptersView } = await import('@/views/AdaptersView.vue')
  const wrapper = mount(AdaptersView, {
    global: { plugins: [pinia], stubs: STUBS },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper }
}

// ─── Initial render ───────────────────────────────────────────────────────────

describe('AdaptersView — initial render', () => {
  it('shows empty-state when there are no instances', async () => {
    const { wrapper } = await mountAdapters({ instances: [] })
    // German translation for adapters.noInstances
    expect(wrapper.text()).toContain('Keine Adapter-Instanzen konfiguriert')
  })

  it('renders one card row per instance', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ id: 1 }), makeInstance({ id: 2, name: 'MQTT' })],
    })
    expect(wrapper.find('[data-testid="adapter-row-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="adapter-row-2"]').exists()).toBe(true)
  })

  it('shows instance name and adapter_type in each row', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ name: 'KNX Test', adapter_type: 'KNX' })],
    })
    expect(wrapper.text()).toContain('KNX Test')
    expect(wrapper.text()).toContain('KNX')
  })

  it('populates the type selector with available types after opening the create form', async () => {
    const { wrapper } = await mountAdapters({ types: ['KNX', 'MQTT'] })
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await flushPromises()
    const select = wrapper.find('[data-testid="select-adapter-type"]')
    expect(select.html()).toContain('KNX')
    expect(select.html()).toContain('MQTT')
  })

  it('renders the MESSAGE config form for new MESSAGE instances', async () => {
    const { wrapper } = await mountAdapters({ types: ['MESSAGE'] })
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('MESSAGE')
    await flushPromises()

    expect(wrapper.text()).toContain('Pushover')
    expect(wrapper.text()).toContain('Telegram')
    expect(wrapper.text()).toContain('seven.io')
  })

  it('renders the MESSAGE config form when editing MESSAGE instances', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ id: 42, adapter_type: 'MESSAGE', name: 'Notifications', config: { providers: {} } })],
    })
    await wrapper.find('[data-testid="btn-expand-42"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Pushover')
    expect(wrapper.text()).toContain('Telegram')
    expect(wrapper.text()).toContain('seven.io')
  })
})

describe('AdaptersView — MODBUS_TCP config form', () => {
  const MODBUS_SCHEMA = {
    type: 'object',
    properties: {
      port: { type: 'integer', default: 502 },
      tls: { type: 'boolean', default: false },
      tls_verify: { type: 'boolean', default: true },
    },
  }

  it('renders the Modbus TCP form for new MODBUS_TCP instances', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: MODBUS_SCHEMA })
    const { wrapper } = await mountAdapters({ types: ['MODBUS_TCP'] })
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('MODBUS_TCP')
    await flushPromises()

    const form = wrapper.findComponent({ name: 'ModbusTcpConfigForm' })
    expect(form.exists()).toBe(true)

    form.vm.$emit('update:modelValue', { port: 802, tls: true })
    await flushPromises()
    expect(form.props('modelValue')).toEqual({ port: 802, tls: true })
  })

  it('keeps the generic schema form for other adapter types', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: MODBUS_SCHEMA })
    const { wrapper } = await mountAdapters({ types: ['MQTT'] })
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('MQTT')
    await flushPromises()

    expect(wrapper.findComponent({ name: 'ModbusTcpConfigForm' }).exists()).toBe(false)
    expect(wrapper.find('.schema-form').exists()).toBe(true)
  })

  it('renders the Modbus TCP form with the TLS hint when editing an instance', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: MODBUS_SCHEMA })
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ id: 7, adapter_type: 'MODBUS_TCP', name: 'PLC', config: { port: 802, tls: true, tls_verify: false } })],
    })
    await wrapper.find('[data-testid="btn-expand-7"]').trigger('click')
    await flushPromises()

    const form = wrapper.findComponent({ name: 'ModbusTcpConfigForm' })
    expect(form.exists()).toBe(true)
    expect(wrapper.find('[data-testid="modbus-tls-verify-disabled-hint"]').exists()).toBe(true)

    form.vm.$emit('update:modelValue', { port: 802, tls: true, tls_verify: true })
    await flushPromises()
    expect(form.props('modelValue')).toEqual({ port: 802, tls: true, tls_verify: true })
    expect(wrapper.find('[data-testid="modbus-tls-verify-disabled-hint"]').exists()).toBe(false)
  })
})

describe('AdaptersView — HTTP_API config form', () => {
  const HTTP_API_SCHEMA = {
    type: 'object',
    properties: { base_url: { type: 'string' }, verify_tls: { type: 'boolean', default: true }, profile: { type: 'object' } },
  }
  const PROFILE = { schema: 1, name: 'Tibber', version: '1', capabilities: { price: { kind: 'poll', request: { path: '/p' }, interval_s: 900 } } }

  it('renders the HTTP_API form for new instances', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: HTTP_API_SCHEMA })
    const { wrapper } = await mountAdapters({ types: ['HTTP_API'] })
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('HTTP_API')
    await flushPromises()

    const form = wrapper.findComponent({ name: 'HttpApiConfigForm' })
    expect(form.exists()).toBe(true)
    form.vm.$emit('update:modelValue', { base_url: 'https://api.tibber.com', verify_tls: true, profile: PROFILE })
    await flushPromises()
    expect(form.props('modelValue').base_url).toBe('https://api.tibber.com')
  })

  it('renders the HTTP_API form when editing an instance', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: HTTP_API_SCHEMA })
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ id: 9, adapter_type: 'HTTP_API', name: 'Tibber', config: { base_url: 'https://api.tibber.com', profile: PROFILE, values: {} } })],
    })
    await wrapper.find('[data-testid="btn-expand-9"]').trigger('click')
    await flushPromises()

    const form = wrapper.findComponent({ name: 'HttpApiConfigForm' })
    expect(form.exists()).toBe(true)
    expect(wrapper.find('[data-testid="http-api-profile-summary"]').text()).toContain('Tibber')
  })

  // Review #1618: an invalid visible draft must not save the stored profile and report success.
  it('blocks saving an instance while its edited profile JSON is invalid', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: HTTP_API_SCHEMA })
    const instance = makeInstance({ id: 9, adapter_type: 'HTTP_API', name: 'Tibber', config: { base_url: 'https://api.tibber.com', profile: PROFILE, values: {} } })
    adapterApiMock.listInstances.mockResolvedValue({ data: [instance] })
    const { wrapper } = await mountAdapters({ instances: [instance] })
    await wrapper.find('[data-testid="btn-expand-9"]').trigger('click')
    await flushPromises()
    const save = () => wrapper.findAll('button').find(b => b.text() === 'Speichern').trigger('click')

    await wrapper.find('[data-testid="http-api-profile"]').setValue('{"schema":')
    await save()
    await flushPromises()
    expect(adapterApiMock.updateInstance).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Das Profil im Formular ist kein gültiges JSON')

    await wrapper.find('[data-testid="http-api-profile"]').setValue(JSON.stringify(PROFILE))
    await save()
    await flushPromises()
    expect(adapterApiMock.updateInstance).toHaveBeenCalledWith(9, expect.objectContaining({ config: expect.objectContaining({ profile: PROFILE }) }))
  })

  it('blocks creating an instance while its profile JSON is invalid', async () => {
    adapterApiMock.schema.mockResolvedValue({ data: HTTP_API_SCHEMA })
    const { wrapper } = await mountAdapters({ types: ['HTTP_API'] })
    const { useAdapterStore } = await import('@/stores/adapters')
    const createSpy = vi.spyOn(useAdapterStore(), 'createInstance').mockResolvedValue(makeInstance({ id: 99, adapter_type: 'HTTP_API' }))
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('HTTP_API')
    await flushPromises()
    await wrapper.find('[data-testid="input-instance-name"]').setValue('Tibber')

    await wrapper.find('[data-testid="http-api-profile"]').setValue('not json')
    await wrapper.find('[data-testid="btn-save-instance"]').trigger('click')
    await flushPromises()
    expect(createSpy).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Das Profil im Formular ist kein gültiges JSON')

    // Leaving the form (another type) drops the mark with it
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('')
    await flushPromises()
    await wrapper.find('[data-testid="select-adapter-type"]').setValue('HTTP_API')
    await flushPromises()
    await wrapper.find('[data-testid="btn-save-instance"]').trigger('click')
    await flushPromises()
    expect(createSpy).toHaveBeenCalledWith('HTTP_API', 'Tibber', expect.any(Object))
  })
})

// ─── Demo mode ───────────────────────────────────────────────────────────────

describe('AdaptersView — demo mode', () => {
  it('hides the "New Instance" button for demo user', async () => {
    const { wrapper } = await mountAdapters({ username: 'demo' })
    expect(wrapper.find('[data-testid="btn-new-instance"]').exists()).toBe(false)
  })

  it('shows the "New Instance" button for admin user', async () => {
    const { wrapper } = await mountAdapters({ username: 'admin' })
    expect(wrapper.find('[data-testid="btn-new-instance"]').exists()).toBe(true)
  })

  it('shows demo-mode banner for demo user', async () => {
    const { wrapper } = await mountAdapters({ username: 'demo' })
    // German translation: "Demo-Modus — Ansicht ist schreibgeschützt."
    expect(wrapper.text()).toContain('Demo-Modus')
  })
})

// ─── Status detail ────────────────────────────────────────────────────────────

describe('AdaptersView — status detail panel', () => {
  it('shows detail panel for adapter with severity=error and status_detail', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ severity: 'error', status_detail: 'connection refused' })],
    })
    expect(wrapper.find('[data-testid="adapter-status-detail-1"]').exists()).toBe(true)
  })

  it('hides detail panel for adapter with severity=ok', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ severity: 'ok', status_detail: '' })],
    })
    expect(wrapper.find('[data-testid="adapter-status-detail-1"]').exists()).toBe(false)
  })

  it('hides detail panel when severity=warning but no detail text', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ severity: 'warning', status_detail: '', status_detail_code: null })],
    })
    expect(wrapper.find('[data-testid="adapter-status-detail-1"]').exists()).toBe(false)
  })

  // #1296: KNX bindings with invalid group addresses — an additional warning on the card
  it('shows the KNX invalid-group-address warning translated, with its params', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({
        severity: 'warning',
        connected: true,
        status_detail: 'Invalid KNX group addresses in 2 binding(s) (b-1: state_group_address=\'1/2/x\'; b-2: group_address=\'32/0/0\')',
        status_detail_code: 'knxInvalidGroupAddresses',
        status_detail_params: { count: 2, examples: "b-1: state_group_address='1/2/x'; b-2: group_address='32/0/0'" },
      })],
    })
    const panel = wrapper.find('[data-testid="adapter-status-detail-1"]')
    expect(panel.exists()).toBe(true)
    expect(panel.classes()).toContain('bg-amber-500/10')
    expect(panel.text()).toContain('Ungültige KNX-Gruppenadressen in 2 Verknüpfung(en)')
    expect(panel.text()).toContain("b-2: group_address='32/0/0'")
  })

  it('shows a connection error as error even when bindings have invalid group addresses', async () => {
    // The backend combines both: an error is never replaced by the GA warning, so the card gets the error.
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({
        severity: 'error',
        connected: false,
        status_detail: 'Tunnel connection could not be established',
        status_detail_code: null,
        status_detail_params: {},
      })],
    })
    const panel = wrapper.find('[data-testid="adapter-status-detail-1"]')
    expect(panel.classes()).toContain('bg-red-500/10')
    expect(panel.text()).toContain('Tunnel connection could not be established')
    expect(panel.text()).not.toContain('Gruppenadressen')
  })
})

// ─── New instance form ────────────────────────────────────────────────────────

describe('AdaptersView — new instance form', () => {
  it('shows the create form when clicking "New Instance"', async () => {
    const { wrapper } = await mountAdapters()
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    expect(wrapper.find('[data-testid="select-adapter-type"]').exists()).toBe(true)
  })

  it('hides the create form when clicking Abbrechen', async () => {
    const { wrapper } = await mountAdapters()
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    // Find the "Abbrechen" cancel button (German for common.cancel)
    const cancelBtn = wrapper.findAll('button').find(b => b.text() === 'Abbrechen')
    await cancelBtn.trigger('click')
    expect(wrapper.find('[data-testid="select-adapter-type"]').exists()).toBe(false)
  })

  it('shows validation error when submitting without type/name', async () => {
    const { wrapper } = await mountAdapters()
    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    await wrapper.find('[data-testid="btn-save-instance"]').trigger('click')
    await flushPromises()
    // German: "Bitte Typ und Name ausfüllen."
    expect(wrapper.text()).toContain('Bitte Typ und Name ausfüllen')
  })

  it('creates instance and closes form when type and name are provided', async () => {
    const newInst = makeInstance({ id: 99, name: 'My KNX', adapter_type: 'KNX' })
    adapterApiMock.createInstance.mockResolvedValue({ data: newInst })
    adapterApiMock.listInstances.mockResolvedValue({ data: [] })

    const { wrapper } = await mountAdapters({ types: ['KNX'] })

    // Get the store so we can spy on createInstance
    const { useAdapterStore } = await import('@/stores/adapters')
    const adStore = useAdapterStore()
    const createSpy = vi.spyOn(adStore, 'createInstance').mockResolvedValue(newInst)

    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')

    // Set adapter type
    const typeSelect = wrapper.find('[data-testid="select-adapter-type"]')
    await typeSelect.setValue('KNX')
    await typeSelect.trigger('change')
    await flushPromises()

    // Set name
    await wrapper.find('[data-testid="input-instance-name"]').setValue('My KNX')

    await wrapper.find('[data-testid="btn-save-instance"]').trigger('click')
    await flushPromises()

    expect(createSpy).toHaveBeenCalledWith('KNX', 'My KNX', expect.any(Object))
    // Form closes on success
    expect(wrapper.find('[data-testid="select-adapter-type"]').exists()).toBe(false)
  })

  it('shows API error message on create failure', async () => {
    adapterApiMock.createInstance.mockRejectedValue({
      response: { data: { detail: 'Duplicate name' } },
    })
    const { wrapper } = await mountAdapters({ types: ['KNX'] })

    const { useAdapterStore } = await import('@/stores/adapters')
    vi.spyOn(useAdapterStore(), 'createInstance').mockRejectedValue({
      response: { data: { detail: 'Duplicate name' } },
    })

    await wrapper.find('[data-testid="btn-new-instance"]').trigger('click')
    const typeSelect = wrapper.find('[data-testid="select-adapter-type"]')
    await typeSelect.setValue('KNX')
    await typeSelect.trigger('change')
    await flushPromises()
    await wrapper.find('[data-testid="input-instance-name"]').setValue('bad')
    await wrapper.find('[data-testid="btn-save-instance"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Duplicate name')
  })
})

// ─── Expand / collapse ────────────────────────────────────────────────────────

describe('AdaptersView — expand / collapse', () => {
  it('reveals action buttons when expand button is clicked', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    // delete button is inside expanded panel (v-if="expanded[a.id]" + v-if="!isDemo")
    expect(wrapper.find('[data-testid="btn-delete-instance"]').exists()).toBe(false)

    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="btn-delete-instance"]').exists()).toBe(true)
  })

  it('collapses the card on a second expand-button click', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="btn-delete-instance"]').exists()).toBe(false)
  })

  it('loads the adapter schema when expanding', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance({ adapter_type: 'MQTT' })] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    expect(adapterApiMock.schema).toHaveBeenCalledWith('MQTT')
  })
})

// ─── Save instance ────────────────────────────────────────────────────────────

describe('AdaptersView — save instance', () => {
  it('calls store.updateInstance when Speichern is clicked', async () => {
    adapterApiMock.updateInstance.mockResolvedValue({ data: makeInstance() })
    adapterApiMock.listInstances.mockResolvedValue({ data: [makeInstance()] })

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    // Find "Speichern" (German for common.save) — excludes the create form's "Erstellen"
    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.updateInstance).toHaveBeenCalledWith(1, expect.any(Object))
    // Shows green success feedback
    expect(wrapper.html()).toContain('bg-green-500/10')
  })

  it('shows error feedback when save fails', async () => {
    adapterApiMock.updateInstance.mockRejectedValue({
      response: { data: { detail: 'Validation error' } },
    })

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Validation error')
  })

  it('sends the live onewire aliases instead of the stale draft snapshot', async () => {
    // "aliases" is edited outside this form (binding-form sensor scan) and excluded
    // from SchemaForm — the draft's copy of it is frozen at initDrafts() time. The
    // background poll is silent and never updates config (see stores/adapters.js),
    // so a save must explicitly refresh and not overwrite an alias persisted
    // elsewhere in the meantime.
    const instance = makeInstance({
      adapter_type: 'ONEWIRE',
      config: { host: 'localhost', port: 4304, aliases: { '28.AA': 'Old Label' } },
    })
    adapterApiMock.listInstances.mockResolvedValue({ data: [instance] })
    adapterApiMock.updateInstance.mockResolvedValue({ data: instance })

    const { wrapper } = await mountAdapters({ instances: [instance] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    // An alias was saved elsewhere (binding form) in the meantime — the next
    // listInstances() response reflects it.
    const updatedInstance = { ...instance, config: { ...instance.config, aliases: { '28.AA': 'New Label' } } }
    adapterApiMock.listInstances.mockResolvedValue({ data: [updatedInstance] })

    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.updateInstance).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ config: expect.objectContaining({ aliases: { '28.AA': 'New Label' } }) }),
    )
  })

  it('falls back to the draft instance when the live refresh no longer lists it', async () => {
    // The instance can vanish from store.instances between the pre-save refresh
    // and the config merge (e.g. deleted concurrently in another session) —
    // the merge must fall back to the draft's own instance data instead of
    // crashing on a missing live.config.
    const instance = makeInstance({
      adapter_type: 'ONEWIRE',
      config: { host: 'localhost', port: 4304, aliases: { '28.AA': 'Old Label' } },
    })
    adapterApiMock.listInstances.mockResolvedValue({ data: [instance] })
    adapterApiMock.updateInstance.mockResolvedValue({ data: instance })

    const { wrapper } = await mountAdapters({ instances: [instance] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    // The pre-save refresh now reports the instance gone.
    adapterApiMock.listInstances.mockResolvedValue({ data: [] })

    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.updateInstance).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ config: expect.objectContaining({ aliases: { '28.AA': 'Old Label' } }) }),
    )
  })

  it('keeps the draft alias value when the refreshed live config has no aliases key', async () => {
    // A legacy/partial config on the backend without an "aliases" key at all must not
    // wipe out the draft's own aliases — only overwrite when the live config actually has it.
    const instance = makeInstance({
      adapter_type: 'ONEWIRE',
      config: { host: 'localhost', port: 4304, aliases: { '28.AA': 'Draft Label' } },
    })
    adapterApiMock.listInstances.mockResolvedValue({ data: [instance] })
    adapterApiMock.updateInstance.mockResolvedValue({ data: instance })

    const { wrapper } = await mountAdapters({ instances: [instance] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    const liveWithoutAliases = { ...instance, config: { host: 'localhost', port: 4304 } }
    adapterApiMock.listInstances.mockResolvedValue({ data: [liveWithoutAliases] })

    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.updateInstance).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ config: expect.objectContaining({ aliases: { '28.AA': 'Draft Label' } }) }),
    )
  })

  it('persists an in-form custom_holidays edit instead of the refreshed live value', async () => {
    // custom_holidays is excluded from SchemaForm (rendered by its own dedicated
    // editor instead) but, unlike onewire's aliases, that editor writes directly
    // into drafts[a.id].config — the pre-save live-refresh merge must not clobber
    // it with the (stale, unedited) value still on the backend.
    const instance = makeInstance({
      adapter_type: 'ZEITSCHALTUHR',
      config: { custom_holidays: ['2026-12-24'] },
    })
    adapterApiMock.listInstances.mockResolvedValue({ data: [instance] })
    adapterApiMock.updateInstance.mockResolvedValue({ data: instance })

    const { wrapper } = await mountAdapters({ instances: [instance] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="edit-holidays"]').trigger('click')

    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.updateInstance).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ config: expect.objectContaining({ custom_holidays: ['2027-01-01'] }) }),
    )
  })

  it('does not refresh before saving for adapter types without excluded fields', async () => {
    // KNX has no excludedSchemaFields() entries — saving must not add an extra
    // pre-save listInstances() round-trip, only the existing post-save refresh.
    const { wrapper } = await mountAdapters({ instances: [makeInstance({ adapter_type: 'KNX' })] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()
    adapterApiMock.listInstances.mockClear()

    const saveBtn = wrapper.findAll('button').find(b => b.text() === 'Speichern')
    await saveBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.listInstances).toHaveBeenCalledTimes(1)
  })
})

// ─── Delete flow ──────────────────────────────────────────────────────────────

describe('AdaptersView — delete flow', () => {
  it('shows the confirm dialog on clicking Löschen', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="btn-delete-instance"]').trigger('click')

    expect(wrapper.find('[data-testid="confirm-btn"]').exists()).toBe(true)
  })

  it('calls store.deleteInstance after confirming', async () => {
    adapterApiMock.deleteInstance.mockResolvedValue({})
    adapterApiMock.listInstances.mockResolvedValue({ data: [] })

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="btn-delete-instance"]').trigger('click')
    await wrapper.find('[data-testid="confirm-btn"]').trigger('click')
    await flushPromises()

    expect(adapterApiMock.deleteInstance).toHaveBeenCalledWith(1)
  })
})

// ─── Test connection ──────────────────────────────────────────────────────────

describe('AdaptersView — test connection', () => {
  it('calls testInstance and shows success feedback', async () => {
    adapterApiMock.testInstance.mockResolvedValue({ data: { success: true, detail: 'Connected!' } })
    adapterApiMock.listInstances.mockResolvedValue({ data: [makeInstance()] })

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    // German: "Verbindung testen"
    const testBtn = wrapper.findAll('button').find(b => b.text() === 'Verbindung testen')
    await testBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.testInstance).toHaveBeenCalledWith(1, expect.any(Object), null)
    expect(wrapper.html()).toContain('bg-green-500/10')
  })

  it('shows error feedback when testInstance fails', async () => {
    adapterApiMock.testInstance.mockRejectedValue({
      response: { data: { detail: 'Timeout' } },
    })

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    const testBtn = wrapper.findAll('button').find(b => b.text() === 'Verbindung testen')
    await testBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Timeout')
  })

  it('shows a generic error when testInstance fails without a response', async () => {
    adapterApiMock.testInstance.mockRejectedValue(new Error('network'))

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    await wrapper.findAll('button').find(b => b.text() === 'Verbindung testen').trigger('click')
    await flushPromises()

    expect(wrapper.find('.bg-red-500\\/10').text()).toBe('Fehler')
  })

  it('does not show the generic test button for MESSAGE instances', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance({ adapter_type: 'MESSAGE', name: 'Nachrichten' })] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('button').some(b => b.text() === 'Verbindung testen')).toBe(false)
  })
})

// ─── Restart instance ─────────────────────────────────────────────────────────

describe('AdaptersView — restart instance', () => {
  it('calls restartInstance and shows success feedback', async () => {
    adapterApiMock.restartInstance.mockResolvedValue({ data: makeInstance({ connected: true }) })
    adapterApiMock.listInstances.mockResolvedValue({ data: [makeInstance()] })

    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    // German: "Neu verbinden"
    const restartBtn = wrapper.findAll('button').find(b => b.text() === 'Neu verbinden')
    await restartBtn.trigger('click')
    await flushPromises()

    expect(adapterApiMock.restartInstance).toHaveBeenCalledWith(1)
    expect(wrapper.html()).toContain('bg-green-500/10')
  })
})

// ─── Binding migration ────────────────────────────────────────────────────────

describe('AdaptersView — binding migration', () => {
  it('migration button is disabled when no same-type targets exist', async () => {
    const { wrapper } = await mountAdapters({
      instances: [makeInstance({ id: 1, adapter_type: 'KNX' })],
    })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    const migrateBtn = wrapper.find('[data-testid="btn-open-migrate-bindings-1"]')
    expect(migrateBtn.attributes('disabled')).toBeDefined()
  })

  it('migration button is enabled when a same-type target exists', async () => {
    const { wrapper } = await mountAdapters({
      instances: [
        makeInstance({ id: 1, adapter_type: 'KNX', name: 'KNX A' }),
        makeInstance({ id: 2, adapter_type: 'KNX', name: 'KNX B' }),
      ],
    })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    const migrateBtn = wrapper.find('[data-testid="btn-open-migrate-bindings-1"]')
    expect(migrateBtn.attributes('disabled')).toBeUndefined()
  })

  it('opens migration modal when clicking the button', async () => {
    const instances = [
      makeInstance({ id: 1, adapter_type: 'KNX', name: 'KNX A' }),
      makeInstance({ id: 2, adapter_type: 'KNX', name: 'KNX B' }),
    ]
    adapterApiMock.listInstances.mockResolvedValue({ data: instances })

    const { wrapper } = await mountAdapters({ instances })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="btn-open-migrate-bindings-1"]').trigger('click')
    expect(wrapper.find('.modal').exists()).toBe(true)
    expect(wrapper.find('[data-testid="select-migration-target"]').exists()).toBe(true)
  })

  it('executes binding migration and shows result', async () => {
    const instances = [
      makeInstance({ id: 1, adapter_type: 'KNX', name: 'KNX A' }),
      makeInstance({ id: 2, adapter_type: 'KNX', name: 'KNX B' }),
    ]
    adapterApiMock.listInstances.mockResolvedValue({ data: instances })

    const { wrapper } = await mountAdapters({ instances })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="btn-open-migrate-bindings-1"]').trigger('click')

    // Select the target (id=2)
    const select = wrapper.find('[data-testid="select-migration-target"]')
    await select.setValue('2')
    await select.trigger('change')

    await wrapper.find('[data-testid="btn-migrate-bindings-confirm"]').trigger('click')
    await flushPromises()

    expect(adapterApiMock.migrateBindings).toHaveBeenCalled()
    expect(wrapper.find('[data-testid="migration-result"]').exists()).toBe(true)
  })
})

// ─── Polling timer ────────────────────────────────────────────────────────────

describe('AdaptersView — polling', () => {
  it('polls fetchAdapters every 10 s', async () => {
    adapterApiMock.listInstances.mockResolvedValue({ data: [makeInstance()] })

    await mountAdapters({ instances: [makeInstance()] })
    expect(adapterApiMock.listInstances).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(10001)
    await flushPromises()

    expect(adapterApiMock.listInstances).toHaveBeenCalledTimes(2)
  })

  it('clears polling timer on unmount', async () => {
    adapterApiMock.listInstances.mockResolvedValue({ data: [] })
    const { wrapper } = await mountAdapters()

    wrapper.unmount()
    vi.advanceTimersByTime(15000)
    await flushPromises()

    expect(adapterApiMock.listInstances).toHaveBeenCalledTimes(1) // only on mount
  })
})

// ─── Modbus unit IDs (#1448) ──────────────────────────────────────────────────

describe('AdaptersView — Modbus unit IDs', () => {
  const modbus = () => makeInstance({ adapter_type: 'MODBUS_TCP', name: 'PLC', config: { host: 'plc' } })
  const testButton = (wrapper) => wrapper.findAll('button').find(b => b.text() === 'Verbindung testen')

  async function openModbus(options = {}) {
    const { wrapper } = await mountAdapters({ instances: [modbus()], ...options })
    await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('sends the typed unit ID and lists the units by outcome', async () => {
    adapterApiMock.testInstance.mockResolvedValue({
      data: { success: true, detail: 'ok', units: { answered: [3, 4], gateway: [5], silent: [7], untested: [] } },
    })
    const wrapper = await openModbus()
    await wrapper.find('[data-testid="modbus-unit-id"]').setValue('7')
    await testButton(wrapper).trigger('click')
    await flushPromises()

    expect(adapterApiMock.testInstance).toHaveBeenCalledWith(1, { host: 'plc' }, 7)
    expect(wrapper.find('[data-testid="unit-result-answered"]').text()).toBe('Antwort von Unit-ID: 3, 4')
    expect(wrapper.find('[data-testid="unit-result-gateway"]').text()).toContain('Zielgerät nicht erreichbar, Unit-ID: 5')
    expect(wrapper.find('[data-testid="unit-result-silent"]').text()).toBe('Keine Antwort von Unit-ID: 7')
    expect(wrapper.find('[data-testid="unit-result-untested"]').exists()).toBe(false)
  })

  it('blocks the connection test while a scan runs and shows why a scan failed', async () => {
    let finish
    adapterApiMock.scanModbusUnits = vi.fn(() => new Promise(resolve => { finish = resolve }))
    const wrapper = await openModbus()
    await wrapper.find('[data-testid="modbus-unit-scan"]').trigger('click')
    expect(testButton(wrapper).attributes('disabled')).toBeDefined()

    finish({ data: { success: false, detail: 'x', detail_code: 'modbusConnectionClosed', detail_params: { host: 'plc', port: 502, reason: 'eof' } } })
    await flushPromises()
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).toContain('plc:502 hat die Verbindung ohne Modbus-Antwort geschlossen: eof')
  })

  it.each([
    [{ response: { data: { detail: 'Verboten' } } }, 'Verboten'],
    [new Error('network'), 'Fehler'],
  ])('shows a failed scan request', async (error, text) => {
    adapterApiMock.scanModbusUnits = vi.fn().mockRejectedValue(error)
    const wrapper = await openModbus()
    await wrapper.find('[data-testid="modbus-unit-scan"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(text)
  })

  it('keeps a failed unit test visible while the live adapter stays connected', async () => {
    adapterApiMock.testInstance.mockResolvedValue({
      data: { success: false, detail: 'silent', units: { answered: [], gateway: [], silent: [7], untested: [] } },
    })
    const wrapper = await openModbus()
    await wrapper.find('[data-testid="modbus-unit-id"]').setValue('7')
    await testButton(wrapper).trigger('click')
    await flushPromises()
    vi.advanceTimersByTime(10001)
    await flushPromises()

    expect(adapterApiMock.listInstances).toHaveBeenCalledTimes(3) // mount, after the test, poll
    expect(wrapper.find('[data-testid="unit-result-silent"]').text()).toBe('Keine Antwort von Unit-ID: 7')
  })

  it('still clears a failure of another action once the adapter is connected', async () => {
    adapterApiMock.updateInstance.mockRejectedValue({ response: { data: { detail: 'Validation error' } } })
    const wrapper = await openModbus()
    await wrapper.findAll('button').find(b => b.text() === 'Speichern').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Validation error')

    vi.advanceTimersByTime(10001)
    await flushPromises()
    expect(wrapper.text()).not.toContain('Validation error')
  })

  it('unblocks the connection test when the panel is closed during a scan', async () => {
    adapterApiMock.scanModbusUnits = vi.fn((_id, _config, _first, _last, signal) =>
      new Promise((_resolve, reject) => signal.addEventListener('abort', () => reject(new Error('canceled')))))
    const wrapper = await openModbus()
    const toggle = async () => {
      await wrapper.find('[data-testid="btn-expand-1"]').trigger('click')
      await flushPromises()
    }
    await wrapper.find('[data-testid="modbus-unit-scan"]').trigger('click')
    await toggle()
    expect(adapterApiMock.scanModbusUnits.mock.calls[0][4].aborted).toBe(true)

    await toggle()
    expect(testButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('offers no unit check in demo mode or for other adapters', async () => {
    const demo = await openModbus({ username: 'demo' })
    expect(demo.find('[data-testid="modbus-unit-check"]').exists()).toBe(false)
    const { wrapper: knx } = await mountAdapters({ instances: [makeInstance()] })
    await knx.find('[data-testid="btn-expand-1"]').trigger('click')
    await flushPromises()
    expect(knx.find('[data-testid="modbus-unit-check"]').exists()).toBe(false)
  })
})
