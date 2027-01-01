// #1617: the HTTP_API instance opens its profile and objects dialog.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const STUBS = {
  SchemaForm:                        { template: '<div class="schema-form" />' },
  KnxConfigForm:                     { template: '<div class="knx-form" />' },
  AnwesenheitConfigForm:             { template: '<div class="anwesenheit-form" />' },
  ZeitschaltuhrCustomHolidaysEditor: { template: '<div />' },
  AnwesenheitDatapointSelector:      { template: '<div class="anwesenheit-selector" />' },
  HttpApiConfigForm:                 { template: '<div class="http-api-form" />' },
  HttpApiProfileSharing: {
    template: '<div class="http-api-sharing" :data-instance="instance.id" :data-admin="String(isAdmin)"><button class="sharing-changed" @click="$emit(\'changed\')" /></div>',
    props: ['instance', 'isAdmin'],
    emits: ['changed'],
  },
  Spinner:  { template: '<span class="spinner" />' },
  Badge:    { template: '<span class="badge"><slot /></span>' },
  Modal: {
    template: '<div v-if="modelValue" class="modal"><button class="modal-close" @click="$emit(\'update:modelValue\', false)" /><slot /></div>',
    props: ['modelValue', 'title', 'maxWidth', 'resizable'],
    emits: ['update:modelValue'],
  },
  ConfirmDialog: {
    template: '<div v-if="modelValue"><button data-testid="confirm-btn" @click="$emit(\'confirm\')" /></div>',
    props: { modelValue: Boolean, title: String, message: String, confirmLabel: String },
    emits: ['confirm', 'update:modelValue'],
  },
}

function makeInstance(overrides = {}) {
  return {
    id: 1,
    adapter_type: 'HTTP_API',
    name: 'Shelly',
    running: true,
    connected: true,
    severity: 'ok',
    registered: true,
    bindings: 0,
    config: { base_url: 'https://shelly.example', profile: {}, values: {} },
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
    testInstance:          vi.fn().mockResolvedValue({ data: { success: true, detail: 'OK' } }),
    restartInstance:       vi.fn().mockResolvedValue({ data: makeInstance() }),
    migrateBindings:       vi.fn().mockResolvedValue({ data: { migrated: 1, skipped: 0 } }),
    anwesenheitHealth:     vi.fn().mockRejectedValue(new Error('n/a')),
    iobrokerImportPreview: vi.fn().mockResolvedValue({ data: { preview: [] } }),
    iobrokerImport:        vi.fn().mockResolvedValue({ data: { created_datapoints: 0, created_bindings: 0, skipped_existing: 0 } }),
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

async function mountAdapters({ instances = [], types = [] } = {}) {
  adapterApiMock.listInstances.mockResolvedValue({ data: instances })
  adapterApiMock.list.mockResolvedValue({
    data: types.map(t => ({ adapter_type: t, hidden: false })),
  })

  const pinia = createPinia()
  setActivePinia(pinia)

  const { useAuthStore } = await import('@/stores/auth')
  useAuthStore().user = { username: 'admin', is_admin: true }

  const { default: AdaptersView } = await import('@/views/AdaptersView.vue')
  const wrapper = mount(AdaptersView, {
    global: { plugins: [pinia], stubs: STUBS },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper }
}

async function expandInstance(wrapper, id = 1) {
  await wrapper.find(`[data-testid="btn-expand-${id}"]`).trigger('click')
  await flushPromises()
}

// ─── HTTP_API profile & objects (#1617) ───────────────────────────────────────

describe('AdaptersView — HTTP_API profile & objects', () => {
  it('opens the dialog for an HTTP_API instance and refreshes after a change', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await expandInstance(wrapper)
    expect(wrapper.find('.http-api-sharing').exists()).toBe(false)
    await wrapper.find('[data-testid="btn-http-api-sharing"]').trigger('click')
    await flushPromises()
    const dialog = wrapper.find('.http-api-sharing')
    expect(dialog.attributes('data-instance')).toBe('1')
    expect(dialog.attributes('data-admin')).toBe('true')
    const calls = adapterApiMock.listInstances.mock.calls.length
    await wrapper.find('.sharing-changed').trigger('click')
    await flushPromises()
    expect(adapterApiMock.listInstances.mock.calls.length).toBe(calls + 1)
    await wrapper.find('.modal-close').trigger('click')
    expect(wrapper.find('.http-api-sharing').exists()).toBe(false)
  })

  it('shows the button only for HTTP_API instances', async () => {
    const { wrapper } = await mountAdapters({ instances: [makeInstance(), makeInstance({ id: 2, adapter_type: 'KNX', config: {} })] })
    await expandInstance(wrapper, 1)
    await expandInstance(wrapper, 2)
    expect(wrapper.findAll('[data-testid="btn-http-api-sharing"]')).toHaveLength(1)
  })
})

// ─── A changed catalog entry on save (#1627, review #1629) ────────────────────

describe('AdaptersView — HTTP_API catalog errors on save', () => {
  const entry = { id: 'acme/heater', name: 'Heater', version: '1', sha256: 'a'.repeat(64), compatible: true }
  const detail = { code: 'entryChanged', message: 'acme/heater changed in the catalog meanwhile', params: { id: entry.id } }
  const TEXT = 'Der Eintrag acme/heater hat sich im Katalog inzwischen geändert. Öffne die Vorschau neu.'

  it('shows a localized error when the catalog changes before creating', async () => {
    const profile = { schema: 1, name: 'Heater', version: '1', capabilities: {} }
    adapterApiMock.httpApiGlobalCatalog = vi.fn().mockResolvedValue({ data: { enabled: true, entries: [entry] } })
    adapterApiMock.httpApiGlobalCatalogEntry = vi.fn().mockResolvedValue({ data: { entry, profile } })
    adapterApiMock.httpApiCatalogSettings = vi.fn().mockResolvedValue({ data: { enabled: true } })
    adapterApiMock.createInstance.mockRejectedValue({ response: { status: 502, data: { detail } } })

    const formStub = STUBS.HttpApiConfigForm
    delete STUBS.HttpApiConfigForm
    try {
      const { wrapper } = await mountAdapters({ types: ['HTTP_API'] })
      const byId = id => wrapper.get(`[data-testid="${id}"]`)
      await byId('btn-new-instance').trigger('click')
      await byId('select-adapter-type').setValue('HTTP_API')
      await byId('input-instance-name').setValue('Heater')
      await byId('http-api-profile-catalog').trigger('click')
      await flushPromises()
      await byId('http-api-catalog-pick-acme/heater').trigger('click')
      await flushPromises()
      await byId('btn-save-instance').trigger('click')
      await flushPromises()

      expect(adapterApiMock.createInstance.mock.calls[0][0].config.catalog_source).toEqual({ id: entry.id, sha256: entry.sha256 })
      const error = wrapper.findAll('div').find(node => node.classes().includes('bg-red-500/10'))
      expect(error.text()).toBe(TEXT)
    } finally {
      STUBS.HttpApiConfigForm = formStub
    }
  })

  it('shows a localized error when the catalog changes before saving an instance', async () => {
    adapterApiMock.updateInstance.mockRejectedValue({ response: { status: 502, data: { detail } } })
    const { wrapper } = await mountAdapters({ instances: [makeInstance()] })
    await expandInstance(wrapper)
    const save = wrapper.findAll('button').find(node => node.attributes('title') === wrapper.vm.$t('adapters.saveTitle'))
    await save.trigger('click')
    await flushPromises()
    expect(adapterApiMock.updateInstance).toHaveBeenCalled()
    expect(wrapper.text()).toContain(TEXT)
    expect(wrapper.text()).not.toContain('entryChanged')
  })
})
