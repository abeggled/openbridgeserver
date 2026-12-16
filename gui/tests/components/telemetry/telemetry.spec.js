/** Usage statistics: consent form, one-time dialog, settings panel (#1238). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const STATUS = {
  config_locked: false,
  basic_consent: null,
  features_consent: null,
  consent_prompt_due: true,
  installation_id: null,
  last_sent_at: null,
  endpoint: 'https://telemetry.example',
}
const ON = { ...STATUS, basic_consent: true, features_consent: false, consent_prompt_due: false, installation_id: 'id-1' }

let api
let wrapper

beforeEach(() => {
  vi.resetModules()
  api = {
    status:      vi.fn().mockResolvedValue({ data: STATUS }),
    saveConsent: vi.fn((basic, features) => Promise.resolve({ data: { ...ON, basic_consent: basic, features_consent: features, installation_id: basic ? 'id-1' : null } })),
    preview:     vi.fn().mockResolvedValue({ data: { schema: 1, installation_id: null } }),
    resetId:     vi.fn().mockResolvedValue({ data: { ...ON, installation_id: 'id-2' } }),
    promptSeen:  vi.fn().mockResolvedValue({ data: { ...STATUS, consent_prompt_due: false } }),
  }
  vi.doMock('@/api/client', () => ({ telemetryApi: api }))
  vi.doMock('@/composables/useTz', () => ({ useTz: () => ({ fmtDateTime: (iso) => `local ${iso}` }) }))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  document.body.innerHTML = ''
  vi.doUnmock('@/api/client')
  vi.doUnmock('@/composables/useTz')
})

const q = (id) => document.querySelector(`[data-testid="${id}"]`)

async function render(name, props = {}) {
  const { default: Component } = await import(`@/components/telemetry/${name}.vue`)
  wrapper = mount(Component, { props, attachTo: document.body })
  await flushPromises()
}

async function click(id) {
  q(id).click()
  await flushPromises()
}

describe('TelemetryConsentForm', () => {
  it('starts with everything off; feature usage needs basic', async () => {
    await render('TelemetryConsentForm')
    expect([q('telemetry-basic').checked, q('telemetry-features').checked]).toEqual([false, false])
    expect(q('telemetry-features').disabled).toBe(true)
    expect(q('telemetry-accept').disabled).toBe(true)

    await click('telemetry-basic')
    await click('telemetry-features')
    expect([q('telemetry-basic').checked, q('telemetry-features').checked]).toEqual([true, true])
    expect(q('telemetry-accept').disabled).toBe(false)

    await click('telemetry-basic')
    expect([q('telemetry-basic').checked, q('telemetry-features').checked]).toEqual([false, false])
    expect(q('telemetry-accept').disabled).toBe(true)
  })

  it('saves the selection on consent', async () => {
    await render('TelemetryConsentForm')
    await click('telemetry-basic')
    await click('telemetry-features')
    await click('telemetry-accept')
    expect(api.saveConsent).toHaveBeenCalledWith(true, true)
    expect(wrapper.emitted('done')).toHaveLength(1)
  })

  it('declines both, whatever is ticked', async () => {
    await render('TelemetryConsentForm')
    await click('telemetry-basic')
    await click('telemetry-decline')
    expect(api.saveConsent).toHaveBeenCalledWith(false, false)
    expect(wrapper.emitted('done')).toHaveLength(1)
  })

  it('previews the choice before it is saved', async () => {
    await render('TelemetryConsentForm')
    await click('telemetry-preview-toggle')
    await click('telemetry-basic')
    await click('telemetry-features')
    expect(api.preview.mock.calls).toEqual([[false], [true]])
    expect(api.saveConsent).not.toHaveBeenCalled()
  })

  it('stays open when saving fails', async () => {
    api.saveConsent.mockRejectedValue(new Error('down'))
    await render('TelemetryConsentForm')
    await click('telemetry-decline')
    expect(q('telemetry-consent-error')).not.toBeNull()
    expect(q('telemetry-decline').disabled).toBe(false)
    expect(wrapper.emitted('done')).toBeUndefined()
  })
})

describe('TelemetryPreview', () => {
  it('reads the payload only when opened', async () => {
    await render('TelemetryPreview', { features: false })
    expect(api.preview).not.toHaveBeenCalled()
    await click('telemetry-preview-toggle')
    expect(JSON.parse(q('telemetry-preview-json').textContent)).toEqual({ schema: 1, installation_id: null })
    expect(q('telemetry-preview-no-id')).not.toBeNull()
    await click('telemetry-preview-toggle')
    expect(q('telemetry-preview-json')).toBeNull()
    expect(api.preview).toHaveBeenCalledTimes(1)
  })

  it('shows a failure', async () => {
    api.preview.mockRejectedValue(new Error('down'))
    await render('TelemetryPreview', { features: false })
    await click('telemetry-preview-toggle')
    expect(q('telemetry-preview-error')).not.toBeNull()
  })

  it.each(['answer', 'failure'])('ignores a late %s of an older request', async (kind) => {
    let settleFirst
    api.preview.mockImplementationOnce(() => new Promise((resolve, reject) => {
      settleFirst = () => (kind === 'answer' ? resolve({ data: { installation_id: 'old' } }) : reject(new Error('late')))
    }))
    api.preview.mockResolvedValueOnce({ data: { installation_id: 'new' } })
    await render('TelemetryPreview', { features: false })
    await click('telemetry-preview-toggle')
    expect(q('telemetry-preview-json')).toBeNull()
    await wrapper.setProps({ revision: 'changed' })
    await flushPromises()
    settleFirst()
    await flushPromises()
    expect(JSON.parse(q('telemetry-preview-json').textContent)).toEqual({ installation_id: 'new' })
    expect(q('telemetry-preview-no-id')).toBeNull()
    expect(q('telemetry-preview-error')).toBeNull()
  })
})

describe('TelemetryConsentDialog', () => {
  async function renderFor(user) {
    const { useAuthStore } = await import('@/stores/auth')
    const auth = useAuthStore()
    auth.user = user
    await render('TelemetryConsentDialog')
    return auth
  }

  it('asks an administrator as soon as the user is known', async () => {
    const auth = await renderFor(null)
    expect(api.status).not.toHaveBeenCalled()
    auth.user = { username: 'admin', is_admin: true }
    await flushPromises()
    expect(q('telemetry-consent-dialog')).not.toBeNull()
  })

  it('never asks anyone else', async () => {
    await renderFor({ username: 'guest', is_admin: false })
    expect(api.status).not.toHaveBeenCalled()
    expect(q('telemetry-consent-dialog')).toBeNull()
  })

  it.each([
    ['already asked, answered or switched off by configuration', () => Promise.resolve({ data: { ...STATUS, consent_prompt_due: false } })],
    ['an unknown status', () => Promise.reject(new Error('down'))],
  ])('stays closed for %s', async (_name, status) => {
    api.status.mockImplementation(status)
    await renderFor({ username: 'admin', is_admin: true })
    expect(q('telemetry-consent-dialog')).toBeNull()
  })

  it('"later" closes it for good without an answer', async () => {
    await renderFor({ username: 'admin', is_admin: true })
    await click('telemetry-later')
    expect(api.promptSeen).toHaveBeenCalledTimes(1)
    expect(api.saveConsent).not.toHaveBeenCalled()
    expect(wrapper.findComponent({ name: 'Modal' }).props('modelValue')).toBe(false)
  })

  it('closes even when "later" cannot be stored', async () => {
    api.promptSeen.mockRejectedValue(new Error('down'))
    await renderFor({ username: 'admin', is_admin: true })
    wrapper.findComponent({ name: 'Modal' }).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(api.promptSeen).toHaveBeenCalledTimes(1)
    expect(wrapper.findComponent({ name: 'Modal' }).props('modelValue')).toBe(false)
  })

  it('closes after an answer', async () => {
    await renderFor({ username: 'admin', is_admin: true })
    await click('telemetry-decline')
    expect(api.saveConsent).toHaveBeenCalledWith(false, false)
    expect(api.promptSeen).not.toHaveBeenCalled()
    expect(wrapper.findComponent({ name: 'Modal' }).props('modelValue')).toBe(false)
  })
})

describe('TelemetrySettingsPanel', () => {
  it('gives and withdraws the consent', async () => {
    await render('TelemetrySettingsPanel')
    expect(q('telemetry-id')).toBeNull()
    await click('telemetry-basic')
    expect(api.saveConsent).toHaveBeenLastCalledWith(true, false)
    expect(q('telemetry-id').textContent).toBe('id-1')
    expect(q('telemetry-last-sent').textContent).toBe('Noch keine')
    await click('telemetry-features')
    expect(api.saveConsent).toHaveBeenLastCalledWith(true, true)
    expect(q('telemetry-features').checked).toBe(true)
    await click('telemetry-basic')
    expect(api.saveConsent).toHaveBeenLastCalledWith(false, false)
    expect(q('telemetry-id')).toBeNull()
  })

  it('resets the ID and renews an open preview', async () => {
    api.status.mockResolvedValue({ data: { ...ON, last_sent_at: '2026-12-16T12:00:00Z' } })
    await render('TelemetrySettingsPanel')
    expect(q('telemetry-last-sent').textContent).toBe('local 2026-12-16T12:00:00Z')
    await click('telemetry-preview-toggle')
    await click('telemetry-reset-id')
    expect(q('telemetry-id').textContent).toBe('id-2')
    expect(api.preview).toHaveBeenCalledTimes(2)
  })

  it('keeps showing the stored choice when saving fails', async () => {
    api.saveConsent.mockRejectedValue(new Error('down'))
    await render('TelemetrySettingsPanel')
    await click('telemetry-basic')
    expect(q('telemetry-save-error')).not.toBeNull()
    expect(q('telemetry-basic').checked).toBe(false)
  })

  it('offers no switch under a hard-off', async () => {
    api.status.mockResolvedValue({ data: { ...STATUS, config_locked: true } })
    await render('TelemetrySettingsPanel')
    expect(q('telemetry-locked')).not.toBeNull()
    expect(q('telemetry-basic')).toBeNull()
  })

  it('can be retried after a failed load', async () => {
    api.status.mockRejectedValueOnce(new Error('down'))
    await render('TelemetrySettingsPanel')
    expect(q('telemetry-load-error')).not.toBeNull()
    await click('telemetry-retry')
    expect(q('telemetry-load-error')).toBeNull()
    expect(q('telemetry-basic')).not.toBeNull()
  })
})
