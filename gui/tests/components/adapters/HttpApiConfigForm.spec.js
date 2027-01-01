import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import HttpApiConfigForm from '@/components/adapters/HttpApiConfigForm.vue'

const PROFILE = {
  schema: 1,
  name: 'Tibber',
  version: '1.0',
  author: 'Beispiel',
  instance_fields: {
    token: { secret: true, label: 'API-Token' },
    home: { type: 'integer', default: 0, description: 'Index' },
    live: { type: 'boolean', required: false },
    site: {},
  },
  capabilities: {
    price: { kind: 'poll', request: { method: 'POST', path: '/gql' }, interval_s: 900 },
    open: { kind: 'command', request: { path: '/open' } },
  },
}

const $ = (name) => `[data-testid="http-api-${name}"]`

function mountForm(modelValue = {}) {
  return mount(HttpApiConfigForm, { props: { modelValue } })
}

function lastEmit(wrapper) {
  const events = wrapper.emitted('update:modelValue')
  return events[events.length - 1][0]
}

describe('HttpApiConfigForm', () => {
  it('shows the stored profile, its summary and the instance fields', () => {
    const wrapper = mountForm({ base_url: 'https://api.tibber.com', profile: PROFILE, values: { token: '[redacted]' } })
    expect(wrapper.find($('base-url')).element.value).toBe('https://api.tibber.com')
    expect(JSON.parse(wrapper.find($('profile')).element.value)).toEqual(PROFILE)
    const summary = wrapper.find($('profile-summary')).text()
    expect(summary).toContain('Tibber')
    expect(summary).toContain('Beispiel')
    expect(summary).toContain('POST /gql')
    expect(summary).toContain('GET /open')
    expect(wrapper.find($('value-token')).attributes('type')).toBe('password')
    expect(wrapper.find($('value-token')).element.value).toBe('[redacted]')
    expect(wrapper.find($('value-home')).attributes('type')).toBe('number')
    expect(wrapper.find($('value-home')).attributes('step')).toBe('1')
    expect(wrapper.find($('value-site')).attributes('type')).toBe('text')
    expect(wrapper.find($('value-live')).attributes('type')).toBe('checkbox')
    expect(wrapper.text()).toContain('API-Token')
    expect(wrapper.text()).toContain('Index')
  })

  it('emits base URL, TLS and values', async () => {
    const wrapper = mountForm({ profile: PROFILE, values: {} })
    await wrapper.find($('base-url')).setValue('https://x.example')
    expect(lastEmit(wrapper).base_url).toBe('https://x.example')
    await wrapper.setProps({ modelValue: lastEmit(wrapper) })
    await wrapper.find($('verify-tls')).setValue(false)
    expect(lastEmit(wrapper).verify_tls).toBe(false)
    await wrapper.find($('value-token')).setValue('abc')
    expect(lastEmit(wrapper).values).toEqual({ token: 'abc' })
    await wrapper.find($('value-home')).setValue('2')
    expect(lastEmit(wrapper).values.home).toBe(2)
    await wrapper.find($('value-home')).setValue('')
    expect(lastEmit(wrapper).values.home).toBeNull()
    await wrapper.find($('value-live')).setValue(true)
    expect(lastEmit(wrapper).values.live).toBe(true)
  })

  it('parses a pasted profile and drops values of fields it no longer has', async () => {
    const wrapper = mountForm({ profile: PROFILE, values: { token: 't', site: 's' } })
    const next = { ...PROFILE, instance_fields: { token: { secret: true } } }
    await wrapper.find($('profile')).setValue(JSON.stringify(next))
    expect(lastEmit(wrapper).profile).toEqual(next)
    expect(lastEmit(wrapper).values).toEqual({ token: 't' })
    expect(wrapper.find($('profile-error')).exists()).toBe(false)
  })

  it('reports invalid JSON without emitting it', async () => {
    const wrapper = mountForm({ profile: PROFILE })
    await wrapper.find($('profile')).setValue('{ broken')
    expect(wrapper.find($('profile-error')).exists()).toBe(true)
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    // The stored profile coming back does not overwrite the text being edited.
    await wrapper.setProps({ modelValue: { profile: { ...PROFILE, name: 'Other' } } })
    expect(wrapper.find($('profile')).element.value).toBe('{ broken')
  })

  it('emits no profile for an emptied text and copes with a scalar JSON', async () => {
    const wrapper = mountForm({ profile: PROFILE, values: { token: 't' } })
    await wrapper.find($('profile')).setValue('   ')
    expect(lastEmit(wrapper).profile).toBeNull()
    await wrapper.find($('profile')).setValue('5')
    expect(lastEmit(wrapper)).toEqual(expect.objectContaining({ profile: 5, values: {} }))
    await wrapper.setProps({ modelValue: lastEmit(wrapper) })
    expect(wrapper.find($('profile-summary')).exists()).toBe(false)
  })

  it('takes over a profile that arrives later, e.g. when an edit panel opens', async () => {
    const wrapper = mountForm({})
    expect(wrapper.find($('profile')).element.value).toBe('')
    await wrapper.setProps({ modelValue: { profile: PROFILE } })
    expect(JSON.parse(wrapper.find($('profile')).element.value)).toEqual(PROFILE)
    // The same profile again leaves the text as it is.
    await wrapper.setProps({ modelValue: { profile: { ...PROFILE } } })
    expect(JSON.parse(wrapper.find($('profile')).element.value)).toEqual(PROFILE)
    await wrapper.setProps({ modelValue: { profile: undefined } })
    expect(wrapper.find($('profile')).element.value).toBe('')
  })

  it('copes with a profile without capabilities, paths or instance fields', async () => {
    const bare = { schema: 1, name: 'Bare', version: '1' }
    const wrapper = mountForm({ profile: bare, values: { token: 't' } })
    expect(wrapper.find($('profile-summary')).findAll('li')).toHaveLength(0)
    await wrapper.setProps({ modelValue: { profile: { ...bare, capabilities: { x: { kind: 'command' } } } } })
    expect(wrapper.find($('profile-summary')).text()).toContain('GET')
    await wrapper.find($('profile')).setValue(JSON.stringify(bare))
    expect(lastEmit(wrapper).values).toEqual({})
  })

  it('loads a profile from a file', async () => {
    const wrapper = mountForm({})
    const input = wrapper.find($('profile-file'))
    const file = new File([JSON.stringify(PROFILE)], 'tibber.json', { type: 'application/json' })
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(lastEmit(wrapper).profile).toEqual(PROFILE)
    Object.defineProperty(input.element, 'files', { value: [], configurable: true })
    const before = wrapper.emitted('update:modelValue').length
    await input.trigger('change')
    expect(wrapper.emitted('update:modelValue').length).toBe(before)
  })
})
