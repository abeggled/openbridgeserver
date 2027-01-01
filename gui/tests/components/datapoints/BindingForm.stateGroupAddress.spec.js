// #1625: the KNX binding form edits the optional feedback group address.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const SHOWN = { ThreeLevel: '1/0/235', TwoLevel: '1/235', Free: '2283' }
const PICKED = { address: '1/0/236', name: 'Licht Status', description: '', dpt: 'DPT5.001' }

let createBinding
let updateBinding

function mockApi(style) {
  createBinding = vi.fn().mockResolvedValue({})
  updateBinding = vi.fn().mockResolvedValue({})
  vi.doMock('@/api/client', () => ({
    dpApi: { createBinding, updateBinding },
    adapterApi: {
      listInstances: vi.fn().mockResolvedValue({ data: [{ id: 'knx-1', name: 'KNX Test', adapter_type: 'KNX' }] }),
      knxDpts: vi.fn().mockResolvedValue({ data: [] }),
    },
    knxprojApi: { listGA: vi.fn().mockResolvedValue({ data: { total: 1, items: [PICKED], group_address_style: style } }) },
    messageArchivesApi: { list: vi.fn().mockResolvedValue({ data: { archives: [] } }) },
  }))
}

const binding = (config = {}) => ({
  id: 'binding-7',
  adapter_instance_id: 'knx-1',
  adapter_type: 'KNX',
  direction: 'BOTH',
  enabled: true,
  config: { group_address: '1/0/234', dpt_id: 'DPT1.001', ...config },
})

async function mountForm(initial, style = 'ThreeLevel') {
  mockApi(style)
  const mod = await import('@/components/datapoints/BindingForm.vue')
  const wrapper = mount(mod.default, {
    props: { dpId: 'dp-1', dpPersistValue: false, dpDataType: 'BOOLEAN', initial },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

async function save(wrapper) {
  await wrapper.find('form').trigger('submit')
  await flushPromises()
}

const stateInput = (wrapper) => wrapper.find('#state_group_address')

beforeEach(() => { vi.resetModules() })
afterEach(() => { vi.doUnmock('@/api/client') })

describe('BindingForm (KNX) feedback group address', () => {
  it.each(Object.keys(SHOWN))('shows a stored address in the %s style and saves it unchanged', async (style) => {
    const wrapper = await mountForm(binding({ state_group_address: '1/0/235' }), style)
    expect(stateInput(wrapper).element.value).toBe(SHOWN[style])
    expect(wrapper.find('label[for="state_group_address"]').text()).toBe('Rückmelde-Gruppenadresse')
    await save(wrapper)
    expect(updateBinding.mock.calls[0][2].config.state_group_address).toBe('1/0/235')
    wrapper.unmount()
  })

  it('saves a typed address with a new binding', async () => {
    const wrapper = await mountForm(null)
    await wrapper.find('[data-testid="select-adapter-instance"]').setValue('knx-1')
    await flushPromises()
    await wrapper.find('#group_address').setValue('1/2/3')
    await stateInput(wrapper).setValue(' 1/2/4 ')
    await save(wrapper)
    expect(createBinding.mock.calls[0][1].config).toMatchObject({ group_address: '1/2/3', state_group_address: '1/2/4' })
    wrapper.unmount()
  })

  it('takes an address from the ETS project without touching command address or DPT', async () => {
    const wrapper = await mountForm(binding())
    await stateInput(wrapper).setValue('Status')
    await vi.waitFor(() => expect(wrapper.find('li').exists()).toBe(true))
    await wrapper.find('li').trigger('click')
    await save(wrapper)
    expect(updateBinding.mock.calls[0][2].config).toEqual({
      group_address: '1/0/234', dpt_id: 'DPT1.001', state_group_address: '1/0/236',
    })
    wrapper.unmount()
  })

  it('removes the stored address when the field is emptied', async () => {
    const wrapper = await mountForm(binding({ state_group_address: '1/0/235' }))
    await stateInput(wrapper).setValue('')
    await save(wrapper)
    expect(updateBinding.mock.calls[0][2].config).not.toHaveProperty('state_group_address')
    wrapper.unmount()
  })

  it.each([['absent', {}], ['null', { state_group_address: null }]])('saves a binding whose address is %s', async (_, config) => {
    const wrapper = await mountForm(binding(config))
    expect(stateInput(wrapper).element.value).toBe('')
    await save(wrapper)
    expect(updateBinding.mock.calls[0][2].config).not.toHaveProperty('state_group_address')
    wrapper.unmount()
  })

  it('does not carry the address over to the next binding shown in the same form', async () => {
    const wrapper = await mountForm(binding({ state_group_address: '1/0/235' }))
    await wrapper.setProps({ initial: { ...binding(), id: 'binding-8' } })
    await flushPromises()
    expect(stateInput(wrapper).element.value).toBe('')
    await save(wrapper)
    expect(updateBinding.mock.calls[0][2].config).not.toHaveProperty('state_group_address')
    wrapper.unmount()
  })
})
