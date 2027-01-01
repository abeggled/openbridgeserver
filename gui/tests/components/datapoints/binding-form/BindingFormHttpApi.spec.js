import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'

import BindingFormHttpApi from '@/components/datapoints/binding-form/BindingFormHttpApi.vue'

const PROFILE = {
  capabilities: {
    price: { kind: 'poll', label: 'Preis', description: 'Aktueller Preis', interval_s: 900 },
    open: { kind: 'command' },
  },
  binding_fields: {
    relay: { type: 'integer', options: [1, 2], default: 1, label: 'Relais' },
    level: { type: 'number', description: 'Stufe' },
    count: { type: 'integer', default: 3 },
    flag: { type: 'boolean', required: false },
    note: { required: false },
    site: { default: 'home' },
    pick: { options: ['a', 'b'] },
  },
}

const $ = (name) => `[data-testid="http-api-${name}"]`

function mountForm(profile = PROFILE, cfg = { capability: '', params: {} }) {
  const state = reactive(cfg)
  const wrapper = mount(BindingFormHttpApi, {
    props: { cfg: state, selectedInstance: profile === null ? null : { config: { profile } } },
  })
  return { wrapper, state }
}

describe('BindingFormHttpApi', () => {
  it('explains a missing profile', () => {
    expect(mountForm(null).wrapper.find($('no-profile')).exists()).toBe(true)
    expect(mountForm('broken').wrapper.find($('no-profile')).exists()).toBe(true)
  })

  it('groups the capabilities by kind and explains the chosen one', async () => {
    const { wrapper, state } = mountForm()
    const groups = wrapper.findAll('optgroup')
    expect(groups.map(g => g.findAll('option').map(o => o.text()))).toEqual([['Preis'], ['open']])
    expect(wrapper.find($('direction-hint')).exists()).toBe(false)
    await wrapper.find($('capability')).setValue('price')
    expect(state.capability).toBe('price')
    expect(wrapper.text()).toContain('Aktueller Preis')
    expect(wrapper.find($('direction-hint')).text()).toContain('900')
    await wrapper.find($('capability')).setValue('open')
    expect(wrapper.find($('direction-hint')).text()).toContain('Schreiben')
  })

  it('renders one input per binding field and writes into params', async () => {
    const { wrapper, state } = mountForm(PROFILE, { capability: 'open', params: {} })
    await wrapper.find($('param-relay')).setValue('2')
    await wrapper.find($('param-level')).setValue('1.5')
    await wrapper.find($('param-flag')).setValue(true)
    await wrapper.find($('param-note')).setValue('hallo')
    expect(state.params).toEqual({ relay: 2, level: 1.5, flag: true, note: 'hallo' })
    expect(wrapper.find($('param-level')).attributes('step')).toBe('any')
    expect(wrapper.find($('param-count')).attributes('step')).toBe('1')
    expect(wrapper.find($('param-count')).attributes('placeholder')).toBe('3')
    expect(wrapper.find($('param-note')).attributes('placeholder')).toBe('')
    expect(wrapper.find($('param-site')).attributes('placeholder')).toBe('home')
    expect(wrapper.find($('param-relay')).text()).toContain('Standard (1)')
    expect(wrapper.find($('param-pick')).findAll('option')[0].text()).toBe('—')
    expect(wrapper.text()).toContain('Relais')
    expect(wrapper.text()).toContain('Stufe')
  })
})
