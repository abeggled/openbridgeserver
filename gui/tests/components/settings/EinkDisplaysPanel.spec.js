import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import EinkDisplaysPanel from '@/components/settings/EinkDisplaysPanel.vue'

const { einkDisplaysApi, visuDevicesApi } = vi.hoisted(() => ({
  einkDisplaysApi: { get: vi.fn(), update: vi.fn() },
  visuDevicesApi: { pages: vi.fn() },
}))
vi.mock('@/api/client', () => ({ einkDisplaysApi, visuDevicesApi }))

const device = {
  name: 'Flur', mac: '021122334455', protocol: 'trmnl', page_id: 'hall',
  width: 800, height: 480, aspect_ratio: '3:2', refresh_rate: 300,
}
const baseUrl = 'http://obs.lan:8080'
const nodes = [
  { id: 'floor', name: 'EG', type: 'LOCATION' },
  { id: 'hall', parent_id: 'floor', name: 'Flur', type: 'PAGE', access: 'readonly' },
  { id: 'private', name: 'Privat', type: 'PAGE', access: 'user' },
]

beforeEach(() => {
  vi.resetAllMocks()
  einkDisplaysApi.get.mockResolvedValue({ data: { base_url: baseUrl, devices: [device] } })
  einkDisplaysApi.update.mockImplementation(async data => ({ data }))
  visuDevicesApi.pages.mockResolvedValue({ data: nodes })
})

async function panel() {
  const wrapper = mount(EinkDisplaysPanel, { global: { stubs: ['HelpButton', 'Spinner'] } })
  await flushPromises()
  return wrapper
}

describe('EinkDisplaysPanel', () => {
  it('edits and removes a registered device, and only offers eligible pages', async () => {
    const wrapper = await panel()
    const fieldset = wrapper.get('fieldset')
    expect(fieldset.findAll('select')[1].findAll('option').map(option => option.element.value)).toEqual(['', 'hall'])
    expect(fieldset.findAll('select')[1].text()).toContain('EG › Flur')
    expect(fieldset.findAll('select')[2].element.value).toBe('3:2')
    await wrapper.get('input[type="url"]').setValue(baseUrl)
    await fieldset.get('input').setValue('Eingang')
    await fieldset.findAll('input')[1].setValue(device.mac)
    await fieldset.findAll('select')[0].setValue(device.protocol)
    await fieldset.findAll('select')[2].setValue(device.aspect_ratio)
    for (const [index, value] of [device.width, device.height, device.refresh_rate].entries()) {
      await fieldset.findAll('input[type="number"]')[index].setValue(value)
    }
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(einkDisplaysApi.update).toHaveBeenLastCalledWith({ base_url: baseUrl, devices: [{ ...device, name: 'Eingang' }] })
    expect(wrapper.get('[role="status"]').text()).toContain('gespeichert')
    await wrapper.get('fieldset button').trigger('click')
    await wrapper.get('form').trigger('submit')
    expect(einkDisplaysApi.update).toHaveBeenLastCalledWith({ base_url: baseUrl, devices: [] })
  })

  it('starts with defaults for a new TRMNL display and reports save errors', async () => {
    einkDisplaysApi.get.mockResolvedValue({ data: { base_url: null, devices: [] } })
    einkDisplaysApi.update.mockRejectedValue(new Error('offline'))
    const wrapper = await panel()
    await wrapper.get('button[type="button"]').trigger('click')
    const fieldset = wrapper.get('fieldset')
    expect(fieldset.findAll('input[type="number"]').map(input => input.element.value)).toEqual(['800', '480', '300'])
    await fieldset.findAll('select')[1].setValue('hall')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toContain('Speichern fehlgeschlagen')
  })

  it('sends the revision it is based on and explains a conflict without dropping the input', async () => {
    einkDisplaysApi.get.mockResolvedValue({ data: { base_url: baseUrl, devices: [device], revision: 'first' } })
    einkDisplaysApi.update.mockImplementationOnce(async data => ({ data: { ...data, revision: 'second' } }))
    const wrapper = await panel()
    const save = async () => {
      await wrapper.get('form').trigger('submit')
      await flushPromises()
      return einkDisplaysApi.update.mock.lastCall[0].revision
    }
    expect(await save()).toBe('first')
    einkDisplaysApi.update.mockRejectedValueOnce({ response: { status: 409 } })
    await wrapper.get('fieldset input').setValue('Eingang')
    expect(await save()).toBe('second')
    expect(wrapper.get('[role="status"]').text()).toContain('an anderer Stelle geändert')
    expect(wrapper.get('fieldset input').element.value).toBe('Eingang')
  })

  it.each([
    ['success', data => ({ data })],
    ['failure', () => Promise.reject(new Error('offline'))],
  ])('locks every field while saving, so that no newer input is lost (%s)', async (_name, answer) => {
    let finish
    einkDisplaysApi.update.mockImplementation(data => new Promise(resolve => { finish = () => resolve(answer(data)) }))
    const wrapper = await panel()
    const locked = () => wrapper.findAll('input, select, button').map(control => control.element.disabled)
    expect(locked()).toHaveLength(12)
    expect(locked()).not.toContain(true)
    await wrapper.get('fieldset input').setValue('Eingang')
    await wrapper.get('form').trigger('submit')
    expect(locked()).not.toContain(false)
    finish()
    await flushPromises()
    expect(locked()).not.toContain(true)
    expect(wrapper.get('fieldset input').element.value).toBe('Eingang')
  })

  it('blocks saving after a failed load or if an assigned page is no longer available', async () => {
    visuDevicesApi.pages.mockResolvedValue({ data: [] })
    const missing = await panel()
    expect(missing.get('button[type="submit"]').attributes()).toHaveProperty('disabled')
    expect(missing.text()).toContain('Seite nicht mehr verfügbar')
    visuDevicesApi.pages.mockRejectedValue(new Error('offline'))
    const error = await panel()
    expect(error.get('[role="status"]').text()).toContain('konnte nicht geladen')
    expect(error.find('button[type="submit"]').exists()).toBe(false)
  })
})
