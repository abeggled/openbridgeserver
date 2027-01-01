// #1617: objects of an HTTP_API profile, export and import/update of a profile.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  httpApiObjectsPreview: vi.fn(),
  httpApiCreateObjects: vi.fn(),
  httpApiExportProfile: vi.fn(),
  httpApiProfilePreview: vi.fn(),
  httpApiApplyProfile: vi.fn(),
  httpApiFixtures: vi.fn(),
  httpApiCatalog: vi.fn(),
  httpApiCatalogEntry: vi.fn(),
  httpApiCatalogSettings: vi.fn(),
  httpApiSaveCatalogSettings: vi.fn(),
}))
vi.mock('@/api/client', () => ({ adapterApi: api }))

import HttpApiProfileSharing from '@/components/adapters/HttpApiProfileSharing.vue'

const INSTANCE = { id: 'inst-1', name: 'Shelly', adapter_type: 'HTTP_API' }

function object(id, status, extra = {}) {
  return {
    object_id: id, capability: 'power', name: `Objekt ${id}`, data_type: 'FLOAT', unit: 'W', tags: ['http_api'],
    direction: 'SOURCE', config: { capability: 'power', params: {} }, value_formula: null, value_map: null,
    status, proposed: status === 'new', datapoint_id: status === 'new' ? null : `dp-${id}`, ...extra,
  }
}

function preview(extra = {}) {
  return {
    name: 'Shelly Pro 2', version: '2.0', author: 'Beispiel', description: 'Zwei Kanäle', previous_version: '1.0',
    capabilities: [
      { id: 'power', kind: 'poll', label: 'Leistung', method: 'GET', path: '/rpc/Switch.GetStatus', query: ['id'], interval_s: 60, change: 'changed' },
      { id: 'switch', kind: 'command', label: '', method: null, path: null, query: [], interval_s: null, change: 'removed' },
    ],
    objects: [object('power_0', 'exists'), object('energy', 'new', { proposed: false }), object('switch_0', 'deleted')],
    affected_bindings: [
      { binding_id: 'b1', datapoint_id: 'dp1', datapoint_name: 'Relais', capability: 'switch', reason: "The profile has no capability 'switch'" },
      { binding_id: 'b2', datapoint_id: 'dp-ohne-name', datapoint_name: null, capability: 'switch' },
    ],
    missing_values: ['token', 'site'],
    dropped_values: [],
    ...extra,
  }
}

const PROFILE = { schema: 1, name: 'Shelly Pro 2', version: '2.0', instance_fields: { token: { secret: true, label: 'Token' }, site: {} } }

function file(text) {
  return { name: 'shelly.json', text: () => Promise.resolve(text) }
}

async function choose(wrapper, text) {
  const input = wrapper.find('[data-testid="http-api-import-file"]')
  Object.defineProperty(input.element, 'files', { value: [file(text)], configurable: true })
  await input.trigger('change')
  await flushPromises()
}

async function mountIt(props = {}) {
  const wrapper = mount(HttpApiProfileSharing, { props: { instance: INSTANCE, isAdmin: true, ...props } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  api.httpApiObjectsPreview.mockResolvedValue({ data: { objects: [object('power_0', 'new'), object('power_1', 'exists'), object('switch_0', 'deleted')], created: 0, errors: [] } })
})

afterEach(() => vi.restoreAllMocks())

describe('HttpApiProfileSharing objects', () => {
  it('lists the objects and proposes the new ones', async () => {
    const wrapper = await mountIt()
    expect(api.httpApiObjectsPreview).toHaveBeenCalledWith('inst-1')
    const row = wrapper.find('[data-testid="http-api-object-power_0"] input')
    expect(row.element.checked).toBe(true)
    expect(wrapper.find('[data-testid="http-api-object-power_1"] input').element.disabled).toBe(true)
    expect(wrapper.find('[data-testid="http-api-object-power_1"]').text()).toContain('Vorhanden')
    expect(wrapper.find('[data-testid="http-api-object-switch_0"]').text()).toContain('Gelöscht')
    expect(wrapper.find('[data-testid="http-api-objects-create"]').text()).toContain('1 Objekte anlegen')
  })

  it('creates the chosen objects and restores deleted ones on request', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-objects-restore"]').setValue(true)
    expect(wrapper.find('[data-testid="http-api-objects-create"]').text()).toContain('2 Objekte anlegen')
    api.httpApiCreateObjects.mockResolvedValue({ data: { objects: [object('power_0', 'exists'), object('switch_0', 'exists')], created: 2, errors: ['x: kaputt'] } })
    await wrapper.find('[data-testid="http-api-objects-create"]').trigger('click')
    await flushPromises()
    expect(api.httpApiCreateObjects).toHaveBeenCalledWith('inst-1', { objects: ['power_0'], restore_missing: true })
    expect(wrapper.find('[data-testid="http-api-objects-result"]').text()).toContain('2 Objekte angelegt.')
    expect(wrapper.find('[data-testid="http-api-objects-result"]').text()).toContain('x: kaputt')
    expect(wrapper.find('[data-testid="http-api-objects-restore"]').exists()).toBe(false)
  })

  it('unchecking an object leaves it out', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-object-power_0"] input').setValue(false)
    expect(wrapper.find('[data-testid="http-api-objects-create"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-testid="http-api-object-power_0"] input').setValue(true)
    expect(wrapper.find('[data-testid="http-api-objects-create"]').attributes('disabled')).toBeUndefined()
  })

  it('shows a profile without objects and load or create errors', async () => {
    api.httpApiObjectsPreview.mockResolvedValueOnce({ data: { objects: [], created: 0, errors: [] } })
    const empty = await mountIt()
    expect(empty.find('[data-testid="http-api-objects-empty"]').exists()).toBe(true)

    api.httpApiObjectsPreview.mockRejectedValueOnce({ response: { data: { detail: 'Die Instanz hat kein gültiges Profil' } } })
    const broken = await mountIt()
    expect(broken.find('[data-testid="http-api-objects-error"]').text()).toBe('Die Instanz hat kein gültiges Profil')

    const wrapper = await mountIt()
    api.httpApiCreateObjects.mockRejectedValue({ response: { data: { detail: [{ msg: 'zu viele' }] } } })
    await wrapper.find('[data-testid="http-api-objects-create"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-objects-error"]').text()).toBe('zu viele')

    api.httpApiCreateObjects.mockRejectedValue({ response: { data: { detail: ['einfach', null] } } })
    await wrapper.find('[data-testid="http-api-objects-create"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-objects-error"]').text()).toBe('einfach; null')

    api.httpApiCreateObjects.mockRejectedValue({ response: { data: { detail: [] } } })
    await wrapper.find('[data-testid="http-api-objects-create"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-objects-error"]').text()).toBe('Objekte konnten nicht angelegt werden')
  })

  it('falls back to a general message', async () => {
    api.httpApiObjectsPreview.mockRejectedValueOnce(new Error('offline'))
    const wrapper = await mountIt()
    expect(wrapper.find('[data-testid="http-api-objects-error"]').text()).toBe('Objekte konnten nicht geladen werden')
  })
})

describe('HttpApiProfileSharing export', () => {
  it('downloads the profile as <name>-<version>.json', async () => {
    const clicks = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { clicks.push(this.download) })
    URL.createObjectURL = vi.fn(() => 'blob:profile')
    URL.revokeObjectURL = vi.fn()
    api.httpApiExportProfile.mockResolvedValue({ data: { name: 'Shelly Pro/2', version: '1.0' } })
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-export"]').trigger('click')
    await flushPromises()
    expect(clicks).toEqual(['Shelly_Pro_2-1.0.json'])
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:profile')

    api.httpApiExportProfile.mockResolvedValue({ data: {} })
    await wrapper.find('[data-testid="http-api-export"]').trigger('click')
    await flushPromises()
    expect(clicks[1]).toBe('profile-0.json')
  })

  it('names what keeps a profile from leaving', async () => {
    api.httpApiExportProfile.mockRejectedValue({ response: { data: { detail: { code: 'secretInProfile', message: 'secret', params: { where: 'description' } } } } })
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-export"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toContain('ein Geheimnis der Instanz steht im Profil (description)')

    api.httpApiExportProfile.mockRejectedValue({ response: { data: { detail: { code: 'somethingNew', message: 'Server says no' } } } })
    await wrapper.find('[data-testid="http-api-export"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toBe('Server says no')

    api.httpApiExportProfile.mockRejectedValue({ response: { data: { detail: '' } } })
    await wrapper.find('[data-testid="http-api-export"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toBe('Export fehlgeschlagen')
  })
})

describe('HttpApiProfileSharing import and update', () => {
  it('is for admins only', async () => {
    const wrapper = await mountIt({ isAdmin: false })
    expect(wrapper.find('[data-testid="http-api-import"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="http-api-export"]').exists()).toBe(true)
  })

  it('opens the file picker', async () => {
    const wrapper = await mountIt()
    const click = vi.spyOn(wrapper.find('[data-testid="http-api-import-file"]').element, 'click').mockImplementation(() => {})
    await wrapper.find('[data-testid="http-api-import"]').trigger('click')
    expect(click).toHaveBeenCalled()
  })

  it('previews an update and applies it after the confirmation and the new values', async () => {
    api.httpApiProfilePreview.mockResolvedValue({ data: preview() })
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify(PROFILE))
    expect(api.httpApiProfilePreview).toHaveBeenCalledWith('inst-1', { profile: PROFILE })
    const view = wrapper.find('[data-testid="http-api-preview"]')
    expect(view.text()).toContain('Shelly Pro 2')
    expect(view.text()).toContain('1.0 → 2.0')
    expect(view.text()).toContain('von Beispiel')
    expect(view.text()).toContain('Zwei Kanäle')
    expect(wrapper.find('[data-testid="http-api-capability-power"]').text()).toContain('GET /rpc/Switch.GetStatus?id')
    expect(wrapper.find('[data-testid="http-api-capability-switch"]').text()).toContain('Entfällt')
    expect(wrapper.find('[data-testid="http-api-affected"]').text()).toContain('Relais')
    expect(wrapper.find('[data-testid="http-api-affected"]').text()).toContain('dp-ohne-name')
    expect(wrapper.find('[data-testid="http-api-affected-b1"]').text()).toContain("no capability 'switch'")
    expect(wrapper.find('[data-testid="http-api-affected-b2"]').text()).not.toContain('·  ·')
    expect(wrapper.find('[data-testid="http-api-value-token"]').attributes('type')).toBe('password')
    expect(wrapper.find('[data-testid="http-api-value-site"]').attributes('type')).toBe('text')
    expect(wrapper.find('[data-testid="http-api-missing-values"]').text()).toContain('Token')
    expect(wrapper.find('[data-testid="http-api-preview-object-energy"] input').element.checked).toBe(false)

    const applyButton = () => wrapper.find('[data-testid="http-api-apply"]')
    expect(applyButton().attributes('disabled')).toBeDefined()
    await wrapper.find('[data-testid="http-api-confirm-removed"]').setValue(true)
    expect(applyButton().attributes('disabled')).toBeDefined() // values missing
    await wrapper.find('[data-testid="http-api-value-token"]').setValue('geheim')
    await wrapper.find('[data-testid="http-api-value-site"]').setValue('Büro')
    expect(applyButton().attributes('disabled')).toBeUndefined()
    await wrapper.find('[data-testid="http-api-preview-object-energy"] input').setValue(true)
    await wrapper.find('[data-testid="http-api-preview-restore"]').setValue(true)

    api.httpApiApplyProfile.mockResolvedValue({ data: { preview: preview(), created: 2, errors: [] } })
    await applyButton().trigger('click')
    await flushPromises()
    expect(api.httpApiApplyProfile).toHaveBeenCalledWith('inst-1', {
      profile: PROFILE,
      values: { token: 'geheim', site: 'Büro' },
      objects: ['energy'],
      restore_missing: true,
      confirm_removed_capabilities: true,
    })
    expect(wrapper.find('[data-testid="http-api-preview"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="http-api-apply-result"]').text()).toContain('2 Objekte angelegt.')
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(api.httpApiObjectsPreview).toHaveBeenCalledTimes(2)
  })

  it('a first import proposes the objects and needs no confirmation', async () => {
    api.httpApiProfilePreview.mockResolvedValue({
      data: preview({ previous_version: null, author: '', description: '', affected_bindings: [], missing_values: [], objects: [object('power_0', 'new')] }),
    })
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify({ name: 'Shelly Pro 2' }))
    const view = wrapper.find('[data-testid="http-api-preview"]')
    expect(view.text()).not.toContain('→')
    expect(wrapper.find('[data-testid="http-api-affected"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="http-api-preview-restore"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="http-api-apply"]').text()).toContain('1 Objekte')
    expect(wrapper.find('[data-testid="http-api-apply"]').attributes('disabled')).toBeUndefined()
  })

  it('a preview without objects shows none and cancel drops it', async () => {
    api.httpApiProfilePreview.mockResolvedValue({ data: preview({ objects: [], missing_values: ['site'] }) })
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify({}))
    expect(wrapper.find('[data-testid="http-api-value-site"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="http-api-preview-object-power_0"]').exists()).toBe(false)
    await wrapper.find('[data-testid="http-api-preview-cancel"]').trigger('click')
    expect(wrapper.find('[data-testid="http-api-preview"]').exists()).toBe(false)
  })

  it('refuses a file that is no JSON and shows server errors', async () => {
    const wrapper = await mountIt()
    await choose(wrapper, '{kaputt')
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toContain('Kein gültiges JSON')
    expect(api.httpApiProfilePreview).not.toHaveBeenCalled()

    api.httpApiProfilePreview.mockRejectedValue({ response: { data: { detail: 'Ungültiges Profil: path starts with /' } } })
    await choose(wrapper, '{}')
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toBe('Ungültiges Profil: path starts with /')

    api.httpApiProfilePreview.mockResolvedValue({ data: preview({ affected_bindings: [], missing_values: [] }) })
    await choose(wrapper, '{}')
    api.httpApiApplyProfile.mockRejectedValue({ response: { data: { detail: { code: 'capabilitiesInUse', message: 'x', bindings: [] } } } })
    await wrapper.find('[data-testid="http-api-apply"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toContain('Bestätige das zuerst')
    expect(wrapper.find('[data-testid="http-api-preview"]').exists()).toBe(true)
  })

  it('ignores an empty file choice', async () => {
    const wrapper = await mountIt()
    const input = wrapper.find('[data-testid="http-api-import-file"]')
    Object.defineProperty(input.element, 'files', { value: [], configurable: true })
    await input.trigger('change')
    await flushPromises()
    expect(api.httpApiProfilePreview).not.toHaveBeenCalled()
  })

  // Review #1620: the server checks the declared type strictly, "42" is no integer.
  it('submits the new instance values in the type the profile declares', async () => {
    api.httpApiProfilePreview.mockResolvedValue({
      data: preview({ affected_bindings: [], objects: [], missing_values: ['site', 'factor', 'eco', 'label'] }),
    })
    const typed = {
      name: 'Typed',
      instance_fields: { site: { type: 'integer' }, factor: { type: 'number' }, eco: { type: 'boolean' }, label: { type: 'string' } },
    }
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify(typed))
    const field = name => wrapper.find(`[data-testid="http-api-value-${name}"]`)
    expect(field('site').attributes()).toMatchObject({ type: 'number', step: '1' })
    expect(field('factor').attributes()).toMatchObject({ type: 'number', step: 'any' })
    expect(field('eco').attributes('type')).toBe('checkbox')
    expect(field('label').attributes('type')).toBe('text')

    const applyButton = () => wrapper.find('[data-testid="http-api-apply"]')
    await field('site').setValue('42')
    await field('factor').setValue('1.5')
    await field('label').setValue('Büro')
    // The unticked checkbox is a value already: false
    expect(applyButton().attributes('disabled')).toBeUndefined()
    await field('site').setValue('')
    expect(applyButton().attributes('disabled')).toBeDefined() // an emptied number is no value
    await field('site').setValue('42')
    await field('eco').setValue(true)

    api.httpApiApplyProfile.mockResolvedValue({ data: { preview: preview(), created: 0, errors: [] } })
    await applyButton().trigger('click')
    await flushPromises()
    expect(api.httpApiApplyProfile.mock.lastCall[1].values).toStrictEqual({ site: 42, factor: 1.5, eco: true, label: 'Büro' })
  })

  // Review #1620: an emptied field falls back to the new default instead of blocking the update.
  it('lets a field with a default or an optional one stay empty', async () => {
    api.httpApiProfilePreview.mockResolvedValue({
      data: preview({ affected_bindings: [], objects: [], missing_values: ['site', 'note', 'token'] }),
    })
    const fields = {
      name: 'Defaults',
      instance_fields: {
        site: { type: 'integer', required: false, default: 42 },
        note: { type: 'string', required: false },
        token: { type: 'string', default: 'abc' },
      },
    }
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify(fields))
    const field = name => wrapper.find(`[data-testid="http-api-value-${name}"]`)
    expect(field('site').attributes('placeholder')).toBe('42')
    expect(field('note').attributes('placeholder')).toBe('')
    const applyButton = () => wrapper.find('[data-testid="http-api-apply"]')
    expect(applyButton().attributes('disabled')).toBeUndefined()

    api.httpApiApplyProfile.mockResolvedValue({ data: { preview: preview(), created: 0, errors: [] } })
    await applyButton().trigger('click')
    await flushPromises()
    expect(api.httpApiApplyProfile.mock.lastCall[1].values).toStrictEqual({ site: null, note: null, token: null })
  })

  it('still asks for a required field without a default', async () => {
    api.httpApiProfilePreview.mockResolvedValue({ data: preview({ affected_bindings: [], objects: [], missing_values: ['site'] }) })
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify({ name: 'Required', instance_fields: { site: { type: 'integer' } } }))
    expect(wrapper.find('[data-testid="http-api-apply"]').attributes('disabled')).toBeDefined()
  })
})

describe('HttpApiProfileSharing test data (#1627)', () => {
  const FIXTURES = { schema: 1, timezone: 'Europe/Zurich', answers: [{ capability: 'power', params: {}, fetched_at: '2026-12-26T14:40:00+01:00', body: { apower: 12 } }] }
  // As the server writes it: the counter is beyond 2**53, so a JavaScript number would round it.
  const TEXT = JSON.stringify(FIXTURES, null, 2).replace('"apower": 12', '"apower": 12,\n        "count": 9007199254740993') + '\n'

  it('shows the trimmed test data and what has no answer yet, then downloads it', async () => {
    api.httpApiFixtures.mockResolvedValue({ data: { fixtures: FIXTURES, missing: ['energy', 'temp'], text: TEXT } })
    const createObjectURL = vi.fn(() => 'blob:x')
    vi.stubGlobal('URL', { createObjectURL, revokeObjectURL: vi.fn() })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const wrapper = await mountIt({ isAdmin: false })
    await wrapper.find('[data-testid="http-api-fixtures"]').trigger('click')
    await flushPromises()
    const shown = wrapper.find('[data-testid="http-api-fixtures-preview"]')
    expect(shown.text()).toContain('"apower": 12')
    expect(shown.text()).toContain('9007199254740993')
    expect(wrapper.find('[data-testid="http-api-fixtures-missing"]').text()).toContain('energy, temp')
    await wrapper.find('[data-testid="http-api-fixtures-download"]').trigger('click')
    expect(click).toHaveBeenCalled()
    // The file is the server's text, byte for byte: the counter keeps its last digit (review #1629).
    expect(await createObjectURL.mock.calls[0][0].text()).toBe(TEXT)
    await wrapper.find('[data-testid="http-api-fixtures-close"]').trigger('click')
    expect(wrapper.find('[data-testid="http-api-fixtures-preview"]').exists()).toBe(false)
    vi.unstubAllGlobals()
  })

  it('cannot download test data without an answer', async () => {
    api.httpApiFixtures.mockResolvedValue({ data: { fixtures: { ...FIXTURES, answers: [] }, missing: [], text: '{}\n' } })
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-fixtures"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-fixtures-missing"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="http-api-fixtures-download"]').element.disabled).toBe(true)
  })

  it('names a secret that stops the export', async () => {
    api.httpApiFixtures.mockRejectedValue(Object.assign(new Error('x'), {
      response: { data: { detail: { code: 'secretInFixtures', message: 'm', params: { where: 'answers[0].body.token' } } } },
    }))
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-fixtures"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-profile-error"]').text()).toContain('answers[0].body.token')
  })
})

describe('HttpApiProfileSharing catalog (#1627)', () => {
  beforeEach(() => {
    api.httpApiCatalog.mockResolvedValue({ data: { enabled: true, url: 'https://c/index.json', entries: [] } })
    api.httpApiCatalogSettings.mockResolvedValue({ data: { enabled: true, url: 'https://c/index.json' } })
  })

  it('offers the catalog only to admins', async () => {
    expect((await mountIt({ isAdmin: false })).find('[data-testid="http-api-catalog-open"]').exists()).toBe(false)
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-open"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-catalog"]').exists()).toBe(true)
    await wrapper.find('[data-testid="http-api-catalog-open"]').trigger('click')
    expect(wrapper.find('[data-testid="http-api-catalog"]').exists()).toBe(false)
  })

  it('previews a catalog profile and takes it over with its source', async () => {
    const source = { id: 'acme/shelly', sha256: 'b'.repeat(64) }
    api.httpApiProfilePreview.mockResolvedValue({ data: preview({ affected_bindings: [], missing_values: [] }) })
    api.httpApiApplyProfile.mockResolvedValue({ data: { preview: preview(), created: 0, errors: [] } })
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-open"]').trigger('click')
    await flushPromises()
    wrapper.findComponent({ name: 'HttpApiProfileCatalog' }).vm.$emit('pick', { profile: PROFILE, source })
    await flushPromises()
    expect(api.httpApiProfilePreview).toHaveBeenCalledWith('inst-1', { profile: PROFILE })
    expect(wrapper.find('[data-testid="http-api-preview-from-catalog"]').exists()).toBe(true)
    await wrapper.find('[data-testid="http-api-apply"]').trigger('click')
    await flushPromises()
    expect(api.httpApiApplyProfile.mock.calls[0][1]).toMatchObject({ profile: PROFILE, catalog: source })
  })

  it('takes a file over without a catalog source', async () => {
    api.httpApiProfilePreview.mockResolvedValue({ data: preview({ affected_bindings: [], missing_values: [] }) })
    api.httpApiApplyProfile.mockResolvedValue({ data: { preview: preview(), created: 0, errors: [] } })
    const wrapper = await mountIt()
    await choose(wrapper, JSON.stringify(PROFILE))
    expect(wrapper.find('[data-testid="http-api-preview-from-catalog"]').exists()).toBe(false)
    await wrapper.find('[data-testid="http-api-apply"]').trigger('click')
    await flushPromises()
    expect(api.httpApiApplyProfile.mock.calls[0][1]).not.toHaveProperty('catalog')
  })
})
