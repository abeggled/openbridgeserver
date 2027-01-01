// #1627: picking a catalog profile in the instance form.
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  httpApiGlobalCatalog: vi.fn(),
  httpApiGlobalCatalogEntry: vi.fn(),
  httpApiCatalogSettings: vi.fn(),
  httpApiCatalog: vi.fn(),
  httpApiCatalogEntry: vi.fn(),
}))
vi.mock('@/api/client', () => ({ adapterApi: api }))

import HttpApiConfigForm from '@/components/adapters/HttpApiConfigForm.vue'

const PROFILE = {
  schema: 1, name: 'AC THOR 9s', version: '1.0', author: 'starwarsfan',
  instance_fields: { site: { required: false } },
  capabilities: { power: { kind: 'poll', request: { path: '/data.jsn' }, value: 'power_ac9', interval_s: 60 } },
}
const ENTRY = {
  id: 'my-pv/ac-thor-9s', name: 'AC THOR 9s', version: '1.0', author: 'starwarsfan', description: '', profile_schema: 1,
  path: 'profiles/my-pv/ac-thor-9s/profile.json', sha256: 'c'.repeat(64),
  compatible: true, installed_version: null, update_available: false, modified: false,
}
const $ = (name) => `[data-testid="http-api-${name}"]`

function lastEmit(wrapper) {
  const events = wrapper.emitted('update:modelValue')
  return events[events.length - 1][0]
}

beforeEach(() => {
  vi.clearAllMocks()
  api.httpApiGlobalCatalog.mockResolvedValue({ data: { enabled: true, url: 'https://c/index.json', entries: [ENTRY] } })
  api.httpApiGlobalCatalogEntry.mockResolvedValue({ data: { entry: ENTRY, profile: PROFILE } })
  api.httpApiCatalogSettings.mockResolvedValue({ data: { enabled: true, url: 'https://c/index.json' } })
})

describe('HttpApiConfigForm catalog', () => {
  it('takes a profile from the catalog and names its entry for the server', async () => {
    const wrapper = mount(HttpApiConfigForm, { props: { modelValue: { base_url: 'http://192.0.2.10', values: { site: 'x', old: 1 } } } })
    expect(wrapper.find('[data-testid="http-api-catalog"]').exists()).toBe(false)
    await wrapper.find($('profile-catalog')).trigger('click')
    await flushPromises()
    expect(api.httpApiGlobalCatalog).toHaveBeenCalledWith(false)
    expect(api.httpApiCatalog).not.toHaveBeenCalled()
    await wrapper.find('[data-testid="http-api-catalog-pick-my-pv/ac-thor-9s"]').trigger('click')
    await flushPromises()
    expect(api.httpApiGlobalCatalogEntry).toHaveBeenCalledWith('my-pv/ac-thor-9s')
    const config = lastEmit(wrapper)
    expect(config).toEqual({
      base_url: 'http://192.0.2.10',
      profile: PROFILE,
      values: { site: 'x' },
      catalog_source: { id: 'my-pv/ac-thor-9s', sha256: 'c'.repeat(64) },
    })
    expect(JSON.parse(wrapper.find($('profile')).element.value)).toEqual(PROFILE)
    expect(wrapper.find('[data-testid="http-api-catalog"]').exists()).toBe(false)
    await wrapper.setProps({ modelValue: config })
    expect(wrapper.find($('profile-origin')).text()).toBe('Aus dem Katalog: my-pv/ac-thor-9s. Beim Speichern prüft OBS den Eintrag.')
  })

  it('makes an edited or cleared profile one of its own again', async () => {
    const source = { id: 'my-pv/ac-thor-9s', sha256: 'c'.repeat(64) }
    const wrapper = mount(HttpApiConfigForm, { props: { modelValue: { profile: PROFILE, catalog_source: source } } })
    await wrapper.find($('profile')).setValue(JSON.stringify({ ...PROFILE, version: '1.1' }))
    expect(lastEmit(wrapper).catalog_source).toBeUndefined()
    await wrapper.find($('profile')).setValue('')
    expect(lastEmit(wrapper)).toMatchObject({ profile: null, catalog_source: undefined })
  })

  it('shows the stored origin of an instance', () => {
    const origin = { catalog_url: 'https://c/index.json', id: 'my-pv/ac-thor-9s', version: '1.0', sha256: 'c'.repeat(64), profile_digest: 'd'.repeat(64) }
    const wrapper = mount(HttpApiConfigForm, { props: { modelValue: { profile: PROFILE, profile_origin: origin } } })
    expect(wrapper.find($('profile-origin')).text()).toBe('Aus dem Katalog: my-pv/ac-thor-9s 1.0')
  })

  it('closes the catalog again', async () => {
    const wrapper = mount(HttpApiConfigForm, { props: { modelValue: {} } })
    await wrapper.find($('profile-catalog')).trigger('click')
    await wrapper.find($('profile-catalog')).trigger('click')
    expect(wrapper.find('[data-testid="http-api-catalog"]').exists()).toBe(false)
  })
})
