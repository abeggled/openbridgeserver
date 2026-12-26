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
