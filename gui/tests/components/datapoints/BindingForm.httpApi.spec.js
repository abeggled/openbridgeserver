import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

let createBinding
let updateBinding

const PROFILE = {
  capabilities: {
    price: { kind: 'poll', interval_s: 900 },
    open: { kind: 'command' },
  },
  binding_fields: { relay: { type: 'integer', required: false } },
}

const INSTANCES = [
  { id: 'api-1', name: 'Tibber', adapter_type: 'HTTP_API', config: { profile: PROFILE } },
  { id: 'mqtt-1', name: 'MQTT Test', adapter_type: 'MQTT', config: {} },
  { id: 'api-2', name: 'Leer', adapter_type: 'HTTP_API' },
]

beforeEach(() => {
  vi.resetModules()
  createBinding = vi.fn().mockResolvedValue({})
  updateBinding = vi.fn().mockResolvedValue({})
  vi.doMock('@/api/client', () => ({
    dpApi: { createBinding, updateBinding },
    adapterApi: {
      listInstances: vi.fn().mockResolvedValue({ data: INSTANCES }),
      knxDpts: vi.fn().mockResolvedValue({ data: [] }),
      knxGroupAddresses: vi.fn().mockResolvedValue({ data: [] }),
      mqttBrowseTopics: vi.fn().mockResolvedValue({ data: [] }),
      mqttSamplePayload: vi.fn().mockResolvedValue({ data: { payload: '{}' } }),
      iobrokerBrowseStates: vi.fn().mockResolvedValue({ data: [] }),
      snmpWalk: vi.fn().mockResolvedValue({ data: [] }),
      getZsuHolidays: vi.fn().mockResolvedValue({ data: [] }),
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

describe('BindingForm — HTTP_API', () => {
  it('hides the direction select and saves a poll as SOURCE', async () => {
    const w = await mountForm()
    await w.find('[data-testid="select-adapter-instance"]').setValue('api-1')
    await flushPromises()
    expect(w.find('[data-testid="select-direction"]').exists()).toBe(false)
    await w.find('[data-testid="http-api-capability"]').setValue('price')
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(createBinding).toHaveBeenCalledWith('dp-1', expect.objectContaining({
      adapter_instance_id: 'api-1',
      direction: 'SOURCE',
      config: { capability: 'price', params: {} },
    }))
    w.unmount()
  })

  it('saves a command as DEST with its parameters', async () => {
    const w = await mountForm()
    await w.find('[data-testid="select-adapter-instance"]').setValue('api-1')
    await flushPromises()
    await w.find('[data-testid="http-api-capability"]').setValue('open')
    await w.find('[data-testid="http-api-param-relay"]').setValue('2')
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(createBinding.mock.calls[0][1]).toEqual(expect.objectContaining({
      direction: 'DEST',
      config: { capability: 'open', params: { relay: 2 } },
    }))
    w.unmount()
  })

  it('keeps the form direction for a capability the profile does not know', async () => {
    const w = await mountForm({
      initial: {
        id: 'b-1', adapter_instance_id: 'api-1', adapter_type: 'HTTP_API', instance_name: 'Tibber',
        direction: 'DEST', enabled: true, config: { capability: 'gone', params: {} },
      },
    })
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(updateBinding.mock.calls[0][2]).toEqual(expect.objectContaining({ direction: 'DEST', config: { capability: 'gone', params: {} } }))
    w.unmount()
  })

  it('keeps the direction while the capability is unknown and copes with an instance without config', async () => {
    const w = await mountForm()
    await w.find('[data-testid="select-adapter-instance"]').setValue('api-1')
    await flushPromises()
    await w.find('[data-testid="http-api-capability"]').setValue('open')
    w.vm.$.setupState.cfg.capability = 'gone'
    await flushPromises()
    expect(w.vm.$.setupState.form.direction).toBe('DEST')
    await w.find('[data-testid="select-adapter-instance"]').setValue('api-2')
    await flushPromises()
    expect(w.find('[data-testid="http-api-no-profile"]').exists()).toBe(true)
    w.unmount()
  })

  it('ignores capability changes of other adapter types', async () => {
    const w = await mountForm()
    await w.find('[data-testid="select-adapter-instance"]').setValue('mqtt-1')
    await flushPromises()
    w.vm.$.setupState.cfg.capability = 'open'
    await flushPromises()
    expect(w.vm.$.setupState.form.direction).toBe('SOURCE')
    w.unmount()
  })
})
