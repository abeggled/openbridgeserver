import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const pushMock = vi.fn()
const connectMock = vi.fn()
const settingsGetMock = vi.fn()

beforeEach(() => {
  vi.resetModules()
  pushMock.mockReset()
  connectMock.mockReset()
  settingsGetMock.mockReset()
  settingsGetMock.mockResolvedValue({ data: { timezone: 'UTC', date_format: 'yyyy/MM/dd', time_format: 'H:mm', language: 'en' } })

  vi.doMock('vue-router', () => ({
    useRouter: () => ({ push: pushMock }),
  }))
  vi.doMock('@/stores/websocket', () => ({
    useWebSocketStore: () => ({ connect: connectMock }),
  }))
})

afterEach(() => {
  vi.doUnmock('vue-router')
  vi.doUnmock('@/stores/websocket')
  vi.doUnmock('@/api/client')
})

async function mountLogin({ authApiMock = {} } = {}) {
  const defaultAuthApi = {
    login: vi.fn().mockResolvedValue({ data: { access_token: 'at', refresh_token: 'rt' } }),
    me:    vi.fn().mockResolvedValue({ data: { id: 1, username: 'admin', is_admin: true } }),
    ...authApiMock,
  }
  vi.doMock('@/api/client', () => ({ authApi: defaultAuthApi, settingsApi: { get: settingsGetMock } }))

  const pinia = createPinia()
  setActivePinia(pinia)

  const { default: LoginView } = await import('@/views/LoginView.vue')
  const wrapper = mount(LoginView, {
    global: { plugins: [pinia] },
  })

  return { wrapper, authApi: defaultAuthApi }
}

describe('LoginView', () => {
  it('renders the username and password inputs', async () => {
    const { wrapper } = await mountLogin()
    expect(wrapper.find('[data-testid="input-username"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="input-password"]').exists()).toBe(true)
  })

  it('renders the submit button', async () => {
    const { wrapper } = await mountLogin()
    expect(wrapper.find('[data-testid="btn-login"]').exists()).toBe(true)
  })

  it('shows the app version string', async () => {
    const { wrapper } = await mountLogin()
    expect(wrapper.text()).toContain('test')
  })

  it('calls auth.login with entered credentials on submit', async () => {
    const { wrapper, authApi } = await mountLogin()

    await wrapper.find('[data-testid="input-username"]').setValue('admin')
    await wrapper.find('[data-testid="input-password"]').setValue('secret')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(authApi.login).toHaveBeenCalledWith('admin', 'secret')
  })

  it('on successful login calls ws.connect() and redirects to /', async () => {
    const { wrapper } = await mountLogin()

    await wrapper.find('[data-testid="input-username"]').setValue('admin')
    await wrapper.find('[data-testid="input-password"]').setValue('secret')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(connectMock).toHaveBeenCalled()
    expect(settingsGetMock).toHaveBeenCalled()
    expect(pushMock).toHaveBeenCalledWith('/')
  })

  it('shows error message when auth.error is set', async () => {
    const { wrapper } = await mountLogin({
      authApiMock: {
        login: vi.fn().mockRejectedValue({ response: { data: { detail: 'Invalid credentials' } } }),
        me:    vi.fn(),
      },
    })

    await wrapper.find('[data-testid="input-username"]').setValue('admin')
    await wrapper.find('[data-testid="input-password"]').setValue('wrong')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).toContain('Invalid credentials')
    expect(pushMock).not.toHaveBeenCalled()
  })

  it('does not redirect on failed login', async () => {
    const { wrapper } = await mountLogin({
      authApiMock: {
        login: vi.fn().mockRejectedValue(new Error('network')),
        me:    vi.fn(),
      },
    })

    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(pushMock).not.toHaveBeenCalled()
  })
})

describe('LoginView on the project birthday', () => {
  let burst

  beforeEach(() => {
    burst = vi.fn()
    vi.doMock('@/components/ui/LogoConfetti.vue', () => ({
      default: { name: 'LogoConfetti', setup: (_, { expose }) => { expose({ burst }); return () => null } },
    }))
  })

  afterEach(() => {
    vi.doUnmock('@/components/ui/LogoConfetti.vue')
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  function today(year, month, day) {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(year, month - 1, day, 12))
  }

  it('bursts confetti from the logo on load and on click', async () => {
    today(2027, 3, 26)
    const { wrapper } = await mountLogin()
    const logo = wrapper.find('[data-testid="login-logo"]')
    expect(burst).toHaveBeenCalledWith(logo.element)
    expect(logo.classes()).toContain('cursor-pointer')
    expect(wrapper.find('[data-occasion="birthday"]').exists()).toBe(true)

    await logo.trigger('click')
    expect(burst).toHaveBeenCalledTimes(2)
  })

  it('makes the logo a named button, so the keyboard can replay the confetti', async () => {
    today(2027, 3, 26)
    const { wrapper } = await mountLogin()
    const logo = wrapper.find('[data-testid="login-logo"]')
    expect(logo.element.tagName).toBe('BUTTON')
    expect(logo.attributes('type')).toBe('button')
    expect(logo.attributes('aria-label')).toBe('Konfetti zum Geburtstag von open bridge server')
  })

  it('keeps the logo a still image on the birthday when motion is reduced', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    today(2027, 3, 26)
    const { wrapper } = await mountLogin()
    const logo = wrapper.find('[data-testid="login-logo"]')
    await logo.trigger('click')
    expect(burst).not.toHaveBeenCalled()
    expect(logo.element.tagName).toBe('DIV')
    expect(logo.attributes('aria-label')).toBeUndefined()
    expect(wrapper.find('[data-occasion="birthday"]').exists()).toBe(true)
  })

  it('keeps the logo still on other days', async () => {
    today(2027, 3, 27)
    const { wrapper } = await mountLogin()
    const logo = wrapper.find('[data-testid="login-logo"]')
    await logo.trigger('click')
    expect(burst).not.toHaveBeenCalled()
    expect(logo.classes()).not.toContain('cursor-pointer')
    expect(logo.element.tagName).toBe('DIV')
    expect(logo.attributes('aria-label')).toBeUndefined()
  })
})
