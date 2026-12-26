// #1627: the profile catalog of an HTTP_API instance — listing, search, picking an entry, settings.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  httpApiCatalog: vi.fn(),
  httpApiCatalogEntry: vi.fn(),
  httpApiCatalogSettings: vi.fn(),
  httpApiSaveCatalogSettings: vi.fn(),
}))
vi.mock('@/api/client', () => ({ adapterApi: api }))

import HttpApiProfileCatalog from '@/components/adapters/HttpApiProfileCatalog.vue'

const INSTANCE = { id: 'inst-1', name: 'Heizstab', adapter_type: 'HTTP_API' }
const URL = 'https://raw.githubusercontent.com/open-bridge-project/openbridgeserver-profiles/main/index.json'

function entry(id, extra = {}) {
  return {
    id, name: `Gerät ${id}`, version: '1.0', author: 'Beispiel', description: '', profile_schema: 1,
    path: `profiles/${id}/profile.json`, sha256: 'a'.repeat(64),
    compatible: true, installed_version: null, update_available: false, modified: false, ...extra,
  }
}

const ENTRIES = [
  entry('my-pv/ac-thor-9s', { name: 'AC THOR 9s', description: 'Heizstab', installed_version: '0.9', update_available: true, modified: true }),
  entry('acme/meter', { author: 'Jemand', installed_version: '1.0' }),
  entry('acme/future', { compatible: false, author: '' }),
]

function failure(detail) {
  return Object.assign(new Error('failed'), { response: { data: { detail } } })
}

async function mountIt() {
  const wrapper = mount(HttpApiProfileCatalog, { props: { instance: INSTANCE } })
  await flushPromises()
  return wrapper
}

const ids = wrapper => wrapper.findAll('[data-testid^="http-api-catalog-entry-"]').map(row => row.attributes('data-testid').replace('http-api-catalog-entry-', ''))

beforeEach(() => {
  vi.clearAllMocks()
  api.httpApiCatalog.mockResolvedValue({ data: { enabled: true, url: URL, entries: ENTRIES } })
  api.httpApiCatalogSettings.mockResolvedValue({ data: { enabled: true, url: URL } })
})

describe('HttpApiProfileCatalog listing', () => {
  it('lists the entries with what they mean for this instance', async () => {
    const wrapper = await mountIt()
    expect(api.httpApiCatalog).toHaveBeenCalledWith('inst-1', false)
    expect(ids(wrapper)).toEqual(['my-pv/ac-thor-9s', 'acme/meter', 'acme/future'])
    const thor = wrapper.find('[data-testid="http-api-catalog-entry-my-pv/ac-thor-9s"]').text()
    expect(thor).toContain('Update verfügbar (installiert: 0.9)')
    expect(thor).toContain('Lokal geändert')
    expect(thor).toContain('Heizstab')
    expect(wrapper.find('[data-testid="http-api-catalog-entry-acme/meter"]').text()).toContain('Installiert')
    expect(wrapper.find('[data-testid="http-api-catalog-entry-acme/future"]').text()).toContain('Neuere OBS-Version nötig')
    expect(wrapper.find('[data-testid="http-api-catalog-pick-acme/future"]').element.disabled).toBe(true)
  })

  it('searches id, name, author and description', async () => {
    const wrapper = await mountIt()
    const search = wrapper.find('[data-testid="http-api-catalog-search"]')
    await search.setValue('heizstab')
    expect(ids(wrapper)).toEqual(['my-pv/ac-thor-9s'])
    await search.setValue('JEMAND')
    expect(ids(wrapper)).toEqual(['acme/meter'])
    await search.setValue('nichts davon')
    expect(wrapper.find('[data-testid="http-api-catalog-empty"]').exists()).toBe(true)
    await search.setValue('  ')
    expect(ids(wrapper)).toHaveLength(3)
  })

  it('reloads the index on request', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-refresh"]').trigger('click')
    await flushPromises()
    expect(api.httpApiCatalog).toHaveBeenLastCalledWith('inst-1', true)
  })

  it('says when the catalog is switched off', async () => {
    api.httpApiCatalog.mockResolvedValue({ data: { enabled: false, url: URL, entries: [] } })
    const wrapper = await mountIt()
    expect(wrapper.find('[data-testid="http-api-catalog-disabled"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="http-api-catalog-search"]').exists()).toBe(false)
  })

  it('shows why the catalog does not load', async () => {
    api.httpApiCatalog.mockRejectedValue(failure({ code: 'httpError', message: 'HTTP 404', params: { status: 404 } }))
    const wrapper = await mountIt()
    expect(wrapper.find('[data-testid="http-api-catalog-error"]').text()).toBe('Der Katalog-Server antwortet mit HTTP 404.')
  })
})

describe('HttpApiProfileCatalog picking', () => {
  it('hands the checked profile and its source on', async () => {
    api.httpApiCatalogEntry.mockResolvedValue({ data: { entry: ENTRIES[0], profile: { schema: 1, name: 'AC THOR 9s' } } })
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-pick-my-pv/ac-thor-9s"]').trigger('click')
    await flushPromises()
    expect(api.httpApiCatalogEntry).toHaveBeenCalledWith('inst-1', 'my-pv/ac-thor-9s')
    expect(wrapper.emitted('pick')).toEqual([[{ profile: { schema: 1, name: 'AC THOR 9s' }, source: { id: 'my-pv/ac-thor-9s', sha256: 'a'.repeat(64) } }]])
  })

  it('shows a profile that fails its check', async () => {
    api.httpApiCatalogEntry.mockRejectedValue(failure({ code: 'hashMismatch', message: 'x', params: { id: 'my-pv/ac-thor-9s' } }))
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-pick-my-pv/ac-thor-9s"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('pick')).toBeUndefined()
    expect(wrapper.find('[data-testid="http-api-catalog-error"]').text()).toContain('my-pv/ac-thor-9s passt nicht zur Prüfsumme')
  })
})

describe('HttpApiProfileCatalog settings', () => {
  it('saves the settings and reloads the catalog', async () => {
    api.httpApiSaveCatalogSettings.mockResolvedValue({ data: { enabled: false, url: 'https://intern.example/index.json' } })
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-settings-toggle"]').trigger('click')
    expect(wrapper.find('[data-testid="http-api-catalog-url"]').element.value).toBe(URL)
    await wrapper.find('[data-testid="http-api-catalog-enabled"]').setValue(false)
    await wrapper.find('[data-testid="http-api-catalog-url"]').setValue('https://intern.example/index.json')
    await wrapper.find('[data-testid="http-api-catalog-settings-save"]').trigger('click')
    await flushPromises()
    expect(api.httpApiSaveCatalogSettings).toHaveBeenCalledWith({ enabled: false, url: 'https://intern.example/index.json' })
    expect(wrapper.find('[data-testid="http-api-catalog-settings"]').exists()).toBe(false)
    expect(api.httpApiCatalog).toHaveBeenLastCalledWith('inst-1', true)
  })

  it('keeps the settings open when saving fails', async () => {
    api.httpApiSaveCatalogSettings.mockRejectedValue(failure([{ msg: 'The catalog URL starts with https://' }]))
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-settings-toggle"]').trigger('click')
    await wrapper.find('[data-testid="http-api-catalog-settings-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="http-api-catalog-settings-error"]').text()).toBe('The catalog URL starts with https://')
    expect(wrapper.find('[data-testid="http-api-catalog-settings"]').exists()).toBe(true)
  })

  it('shows settings that do not load', async () => {
    api.httpApiCatalogSettings.mockRejectedValue(new Error('network'))
    const wrapper = await mountIt()
    await wrapper.find('[data-testid="http-api-catalog-settings-toggle"]').trigger('click')
    expect(wrapper.find('[data-testid="http-api-catalog-settings-error"]').text()).toBe('Einstellungen konnten nicht geladen werden')
  })
})
