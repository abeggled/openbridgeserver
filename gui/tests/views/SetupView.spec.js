/**
 * First-run setup page (#1229).
 *
 * An installation without an owner serves nothing but this page: no login, no
 * API. The form therefore has to validate locally and translate the two
 * outcomes the backend can still produce (already claimed / failed).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const push = vi.fn()
const markSetupComplete = vi.fn()
const wsConnect = vi.fn()
let saveConsent

beforeEach(() => {
  vi.resetModules()
  push.mockReset()
  markSetupComplete.mockReset()
  wsConnect.mockReset()
})

afterEach(() => {
  localStorage.clear()
  vi.doUnmock('@/api/client')
  vi.doUnmock('@/stores/websocket')
  vi.doUnmock('@/utils/setupStatus')
  vi.doUnmock('vue-router')
})

async function mountSetup({
  createOwner = vi.fn().mockResolvedValue({ data: { username: 'admin' } }),
  login = vi.fn().mockResolvedValue({ data: { access_token: 'a', refresh_token: 'r' } }),
  promptDue = true,
} = {}) {
  saveConsent = vi.fn().mockResolvedValue({ data: {} })
  vi.doMock('@/api/client', () => ({
    setupApi: { createOwner, status: vi.fn() },
    authApi: { login, me: vi.fn().mockResolvedValue({ data: { username: 'admin', is_admin: true } }) },
    settingsApi: { get: vi.fn().mockRejectedValue(new Error('none')), displaySettings: vi.fn().mockRejectedValue(new Error('none')) },
    telemetryApi: { status: vi.fn().mockResolvedValue({ data: { consent_prompt_due: promptDue } }), saveConsent },
  }))
  vi.doMock('@/stores/websocket', () => ({ useWebSocketStore: () => ({ connect: wsConnect }) }))
  vi.doMock('@/utils/setupStatus', () => ({ markSetupComplete, fetchSetupRequired: vi.fn(), resetSetupStatusCache: vi.fn() }))
  vi.doMock('vue-router', () => ({ useRouter: () => ({ push }) }))

  const { default: SetupView } = await import('@/views/SetupView.vue')
  const wrapper = mount(SetupView, {
    global: { stubs: { Spinner: { template: '<span class="spinner" />' } } },
  })
  await flushPromises()
  return { wrapper, createOwner }
}

async function fill(wrapper, { username = 'admin', password = 'a-good-password', repeat = password } = {}) {
  await wrapper.find('[data-testid="setup-username"]').setValue(username)
  await wrapper.find('[data-testid="setup-password"]').setValue(password)
  await wrapper.find('[data-testid="setup-password-repeat"]').setValue(repeat)
  await wrapper.find('form').trigger('submit')
  await flushPromises()
}

describe('SetupView — validation', () => {
  it('refuses an empty username without calling the API', async () => {
    const { wrapper, createOwner } = await mountSetup()
    await fill(wrapper, { username: '   ' })

    expect(createOwner).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="setup-error"]').text()).toBe('Bitte einen Benutzernamen eingeben.')
  })

  it('refuses a password below the backend minimum', async () => {
    const { wrapper, createOwner } = await mountSetup()
    await fill(wrapper, { password: 'short' })

    expect(createOwner).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="setup-error"]').text()).toContain('mindestens 8 Zeichen')
  })

  it('refuses two passwords that do not match', async () => {
    const { wrapper, createOwner } = await mountSetup()
    await fill(wrapper, { password: 'a-good-password', repeat: 'a-different-password' })

    expect(createOwner).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="setup-error"]').text()).toContain('stimmen nicht überein')
  })
})

describe('SetupView — claiming the installation', () => {
  it('creates the owner with a trimmed username; a failing login hands over to the login page', async () => {
    const { wrapper, createOwner } = await mountSetup({ login: vi.fn().mockRejectedValue(new Error('down')) })
    await fill(wrapper, { username: '  owner  ' })

    expect(createOwner).toHaveBeenCalledWith('owner', 'a-good-password')
    expect(markSetupComplete).toHaveBeenCalled()
    expect(push).toHaveBeenCalledWith({ name: 'Login' })
    expect(wrapper.find('[data-testid="setup-telemetry"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="setup-error"]').exists()).toBe(false)
  })

  it('reports an installation that was claimed in the meantime', async () => {
    const createOwner = vi.fn().mockRejectedValue({ response: { status: 409 } })
    const { wrapper } = await mountSetup({ createOwner })
    await fill(wrapper)

    expect(wrapper.find('[data-testid="setup-error"]').text()).toContain('bereits abgeschlossen')
    expect(push).not.toHaveBeenCalled()
    expect(markSetupComplete).not.toHaveBeenCalled()
  })

  it('reports any other failure without leaving setup mode', async () => {
    const createOwner = vi.fn().mockRejectedValue(new Error('network'))
    const { wrapper } = await mountSetup({ createOwner })
    await fill(wrapper)

    expect(wrapper.find('[data-testid="setup-error"]').text()).toContain('konnte nicht angelegt werden')
    expect(push).not.toHaveBeenCalled()
    expect(markSetupComplete).not.toHaveBeenCalled()
  })

  it('re-enables the submit button after a failure', async () => {
    const createOwner = vi.fn().mockRejectedValue(new Error('network'))
    const { wrapper } = await mountSetup({ createOwner })
    await fill(wrapper)

    expect(wrapper.find('[data-testid="setup-submit"]').attributes('disabled')).toBeUndefined()
  })
})

describe('SetupView — usage statistics step (#1238)', () => {
  it('asks in a step of its own that only an answer leaves', async () => {
    const { wrapper } = await mountSetup()
    await fill(wrapper)

    expect(wrapper.find('[data-testid="setup-telemetry"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="setup-submit"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="telemetry-later"]').exists()).toBe(false)
    expect(push).not.toHaveBeenCalled()

    await wrapper.find('[data-testid="telemetry-decline"]').trigger('click')
    await flushPromises()
    expect(saveConsent).toHaveBeenCalledWith(false, false)
    expect(wsConnect).toHaveBeenCalled()
    expect(push).toHaveBeenCalledWith('/')
  })

  it('is left out when the configuration switches telemetry off', async () => {
    const { wrapper } = await mountSetup({ promptDue: false })
    await fill(wrapper)

    expect(wrapper.find('[data-testid="setup-telemetry"]').exists()).toBe(false)
    expect(saveConsent).not.toHaveBeenCalled()
    expect(push).toHaveBeenCalledWith('/')
  })
})
