// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import KameraWidget from './Widget.vue'
import { AUTH_TOKEN_REFRESHED_EVENT, notifyAuthTokenRefreshed } from '@/utils/authEvents'

const router = vi.hoisted(() => ({ push: vi.fn(), back: vi.fn() }))
const storeState = vi.hoisted(() => ({ isAdmin: false }))
const route = reactive({ params: { id: 'overview' }, fullPath: '/overview' })

vi.mock('vue-router', () => ({
  useRouter: () => router,
  useRoute: () => route,
}))
vi.mock('@/stores/visu', () => ({
  useVisuStore: () => ({
    getNode: (id: string) => (id === 'big-cam' ? { id, type: 'PAGE', parent_id: null, access: null } : undefined),
    getChildren: () => [],
    hasSessionToken: () => false,
    isLoggedIn: false,
    get isAdmin() { return storeState.isAdmin },
  }),
}))

function mountWidget(
  config: Record<string, unknown> = {
    url: 'http://camera.local/stream',
    useProxy: true,
  },
  editorMode = false,
  pageId?: string | null,
  sessionToken?: string | null,
  widgetPath?: string[],
) {
  return mount(KameraWidget, {
    props: {
      config,
      datapointId: null,
      value: null,
      statusValue: null,
      editorMode,
      pageId,
      sessionToken,
      widgetPath,
    },
    global: {
      mocks: { $t: (key: string) => key },
    },
  })
}

beforeEach(() => {
  localStorage.setItem('visu_jwt', 'jwt-1')
})

afterEach(() => {
  storeState.isAdmin = false
  localStorage.clear()
  window.history.replaceState(null, '')
  router.push.mockReset()
  router.back.mockReset()
})

describe('Kamera Widget.vue', () => {
  it('rebuilds the proxy URL with the renewed token', async () => {
    const wrapper = mountWidget()
    expect(wrapper.find('img').attributes('src')).toContain('_token=jwt-1')

    localStorage.setItem('visu_jwt', 'jwt-2')
    notifyAuthTokenRefreshed()
    await wrapper.vm.$nextTick()

    expect(wrapper.find('img').attributes('src')).toContain('_token=jwt-2')
    expect(wrapper.find('img').attributes('src')).not.toContain('jwt-1')
  })

  it('drops the token from the proxy URL when the session ends', async () => {
    const wrapper = mountWidget()
    expect(wrapper.find('img').attributes('src')).toContain('_token=jwt-1')

    // Endgültig abgelehnte Erneuerung: die Tokens sind geräumt, der laufende
    // Stream zöge sonst weiter mit dem Token der beendeten Anmeldung.
    localStorage.removeItem('visu_jwt')
    window.dispatchEvent(new CustomEvent('visu:unauthorized'))
    await wrapper.vm.$nextTick()

    expect(wrapper.find('img').attributes('src')).not.toContain('_token=')
    expect(wrapper.find('img').attributes('src')).not.toContain('jwt-1')
    wrapper.unmount()
  })

  it('removes its session-end listener on unmount', () => {
    const removeListener = vi.spyOn(window, 'removeEventListener')
    const wrapper = mountWidget()

    wrapper.unmount()

    expect(removeListener).toHaveBeenCalledWith('visu:unauthorized', expect.any(Function))
    removeListener.mockRestore()
  })

  it('removes its token listener on unmount', () => {
    const removeListener = vi.spyOn(window, 'removeEventListener')
    const wrapper = mountWidget()

    wrapper.unmount()

    expect(removeListener).toHaveBeenCalledWith(AUTH_TOKEN_REFRESHED_EVENT, expect.any(Function))
    removeListener.mockRestore()
  })

  it('omits the token parameter when no session is stored', () => {
    localStorage.removeItem('visu_jwt')
    const wrapper = mountWidget()
    expect(wrapper.find('img').attributes('src')).not.toContain('_token=')
  })

  // ── Zugangsdaten bleiben auf dem Server (#1504) ─────────────────────────────
  function proxyParams(wrapper: ReturnType<typeof mountWidget>): URLSearchParams {
    const src = wrapper.get('img').attributes('src') ?? ''
    expect(src.startsWith('/api/v1/camera/proxy?')).toBe(true)
    return new URLSearchParams(src.split('?')[1])
  }

  const CREDENTIAL_PARAMS = ['username', 'password', 'apikey_param', 'apikey_value']

  it.each([
    ['basic', { authType: 'basic', username: 'admin', password: '[redacted]' }],
    ['legacy basic', { authType: 'Basic Auth (Benutzername / Passwort)', username: 'admin', password: '[redacted]' }],
    ['api key', { authType: 'apikey', apiKeyParam: 'token', apiKeyValue: '[redacted]' }],
    ['legacy api key', { authType: 'API-Key (Query-Parameter)', apiKeyParam: 'token', apiKeyValue: '[redacted]' }],
  ])('forces the proxy for %s credentials and never sends them from the viewer', (_name, auth) => {
    const wrapper = mountWidget({
      url: 'http://camera.local/stream.mjpeg',
      streamType: 'mjpeg',
      useProxy: false,
      ...auth,
    }, false, 'page-1')

    const params = proxyParams(wrapper)
    expect(params.get('url')).toBe('http://camera.local/stream.mjpeg')
    expect(params.get('page_id')).toBe('page-1')
    for (const name of CREDENTIAL_PARAMS) expect(params.has(name)).toBe(false)
    expect(wrapper.html()).not.toContain('redacted')
  })

  it('sends draft basic credentials only from the admin editor preview', () => {
    storeState.isAdmin = true
    const wrapper = mountWidget({
      url: 'http://camera.local/stream.mjpeg',
      authType: 'basic',
      username: 'admin',
      password: 'secret',
    }, true, 'page-1')

    const params = proxyParams(wrapper)
    expect(params.get('editor_preview')).toBe('1')
    expect(params.get('username')).toBe('admin')
    expect(params.get('password')).toBe('secret')
  })

  it('sends a draft API key only from the admin editor preview', () => {
    storeState.isAdmin = true
    const wrapper = mountWidget({
      url: 'http://camera.local/stream.mjpeg',
      authType: 'apikey',
      apiKeyParam: 'token',
      apiKeyValue: 'abc123',
    }, true, 'page-1')

    const params = proxyParams(wrapper)
    expect(params.get('apikey_param')).toBe('token')
    expect(params.get('apikey_value')).toBe('abc123')
    expect(params.has('username')).toBe(false)
  })

  it('sends no credentials from the editor preview when none are set', () => {
    storeState.isAdmin = true
    const wrapper = mountWidget({ url: 'http://camera.local/stream.mjpeg', authType: 'none', useProxy: true }, true)

    const params = proxyParams(wrapper)
    for (const name of CREDENTIAL_PARAMS) expect(params.has(name)).toBe(false)
  })

  // Delegierte Seiten-Bearbeiter sind keine Admins: die Entwurfs-Route gibt ihnen 403,
  // also lädt ihr Editor die gespeicherte Kamera über die Seite (#1504, Review).
  it('does not require admin draft mode for a stored redacted camera in the editor', () => {
    const widget = mountWidget({
      url: 'http://camera.local/snapshot.jpg',
      streamType: 'snapshot',
      useProxy: false,
      authType: 'apikey',
      apiKeyParam: 'token',
      apiKeyValue: '[redacted]',
    }, true, 'page-1')
    try {
      const params = proxyParams(widget)
      expect(params.has('editor_preview')).toBe(false)
      expect(params.get('page_id')).toBe('page-1')
      for (const name of CREDENTIAL_PARAMS) expect(params.has(name)).toBe(false)
    } finally {
      widget.unmount()
    }
  })

  it('loads a proxied camera without credentials through the page in a delegated editor', () => {
    const wrapper = mountWidget(undefined, true, 'page-1')

    const params = proxyParams(wrapper)
    expect(params.has('editor_preview')).toBe(false)
    expect(params.get('page_id')).toBe('page-1')
  })

  it.each([
    ['basic without user name', { authType: 'basic', username: '', password: 'secret' }],
    ['api key without value', { authType: 'apikey', apiKeyParam: 'token', apiKeyValue: '' }],
    ['api key without parameter', { authType: 'apikey', apiKeyParam: '', apiKeyValue: 'abc' }],
  ])('loads the camera directly for %s', (_name, auth) => {
    const wrapper = mountWidget({ url: 'http://camera.local/stream.mjpeg', useProxy: false, ...auth })
    expect(wrapper.get('img').attributes('src')).toBe('http://camera.local/stream.mjpeg')
  })

  it('refuses HLS with credentials instead of playing it through the proxy', () => {
    const wrapper = mountWidget({
      url: 'http://camera.local/live.m3u8',
      streamType: 'hls',
      authType: 'basic',
      username: 'admin',
      password: '[redacted]',
    }, false, 'page-1')

    expect(wrapper.find('[data-testid="kamera-hls-credentials"]').text()).toBe('widgets.kamera.hlsCredentialsUnsupported')
    expect(wrapper.find('video').exists()).toBe(false)
  })

  it('adds the viewer page id to proxied camera URLs', () => {
    const wrapper = mountWidget(undefined, false, 'page-1')

    const src = wrapper.get('img').attributes('src')
    expect(src).toBeDefined()
    if (!src) return
    const params = new URLSearchParams(src.split('?')[1])

    expect(src.startsWith('/api/v1/camera/proxy?')).toBe(true)
    expect(params.get('url')).toBe('http://camera.local/stream')
    expect(params.get('_token')).toBe('jwt-1')
    expect(params.get('page_id')).toBe('page-1')
  })

  it('names the requesting widget so the proxy picks its own configuration', () => {
    const wrapper = mountWidget(undefined, false, 'page-1', null, ['plan', 'mini-1'])

    const src = wrapper.get('img').attributes('src') ?? ''
    const params = new URLSearchParams(src.split('?')[1])
    expect(params.getAll('widget_id')).toEqual(['plan', 'mini-1'])
  })

  it('adds the protected page session token to proxied camera URLs', () => {
    const wrapper = mountWidget(undefined, false, 'page-1', 'session-1')

    const src = wrapper.get('img').attributes('src')
    expect(src).toBeDefined()
    if (!src) return
    const params = new URLSearchParams(src.split('?')[1])

    expect(params.get('session_token')).toBe('session-1')
  })

  it('marks proxied editor previews so draft camera URLs are not page-config scoped', () => {
    storeState.isAdmin = true
    const wrapper = mountWidget(undefined, true, 'page-1', 'session-1')

    const src = wrapper.get('img').attributes('src')
    expect(src).toBeDefined()
    if (!src) return
    const params = new URLSearchParams(src.split('?')[1])

    expect(params.get('editor_preview')).toBe('1')
  })

  it('shows placeholder in editor mode when no URL', () => {
    const wrapper = mountWidget({ url: '', streamType: 'mjpeg' }, true)
    expect(wrapper.text()).toContain('widgets.kamera.configureUrl')
  })

  it('applies aspect ratio and object fit styles', () => {
    const wrapper = mountWidget({
      url: 'http://camera.local/stream.mjpeg',
      streamType: 'mjpeg',
      authType: 'none',
      aspectRatio: '4/3',
      objectFit: 'cover',
    })
    const img = wrapper.find('img')
    // jsdom >= 31.0.1 serialises the ratio as `4 / 3`, older versions as `4/3`.
    expect(img.attributes('style')).toMatch(/aspect-ratio: 4\s*\/\s*3/)
    expect(img.attributes('style')).toContain('object-fit: cover')
  })
})

describe('Kamera Widget.vue — click action', () => {
  const cam = { url: 'http://camera.local/stream.mjpeg', streamType: 'mjpeg' }

  function setHistoryBack(back: string | null) {
    window.history.replaceState({ back }, '')
  }

  it('does nothing on tap by default and shows no pointer cursor', async () => {
    setHistoryBack('/previous')
    const wrapper = mountWidget({ ...cam, targetNodeId: 'big-cam' })

    await wrapper.get('[data-testid="kamera-widget"]').trigger('click')

    expect(router.push).not.toHaveBeenCalled()
    expect(router.back).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="kamera-widget"]').classes()).not.toContain('cursor-pointer')
  })

  it('ignores an unknown click action', async () => {
    const wrapper = mountWidget({ ...cam, clickAction: 'bogus', targetNodeId: 'big-cam' })

    await wrapper.get('img').trigger('click')

    expect(router.push).not.toHaveBeenCalled()
  })

  it('opens the configured page when the image is tapped', async () => {
    const wrapper = mountWidget({ ...cam, clickAction: 'navigate', targetNodeId: 'big-cam' })

    expect(wrapper.get('[data-testid="kamera-widget"]').classes()).toContain('cursor-pointer')
    await wrapper.get('img').trigger('click')

    expect(router.push).toHaveBeenCalledWith({ name: 'viewer', params: { id: 'big-cam' } })
  })

  it('is not clickable to open a page while no page is chosen', async () => {
    const wrapper = mountWidget({ ...cam, clickAction: 'navigate' })

    expect(wrapper.get('[data-testid="kamera-widget"]').classes()).not.toContain('cursor-pointer')
    await wrapper.get('img').trigger('click')

    expect(router.push).not.toHaveBeenCalled()
  })

  it('goes back to the previous page when tapped', async () => {
    setHistoryBack('/overview')
    const wrapper = mountWidget({ ...cam, clickAction: 'back' })

    expect(wrapper.get('[data-testid="kamera-widget"]').classes()).toContain('cursor-pointer')
    await wrapper.get('img').trigger('click')

    expect(router.back).toHaveBeenCalledTimes(1)
    expect(router.push).not.toHaveBeenCalled()
  })

  it('falls back to the configured page without history', async () => {
    setHistoryBack(null)
    const wrapper = mountWidget({ ...cam, clickAction: 'back', targetNodeId: 'big-cam' })

    await wrapper.get('img').trigger('click')

    expect(router.back).not.toHaveBeenCalled()
    expect(router.push).toHaveBeenCalledWith({ name: 'viewer', params: { id: 'big-cam' } })
  })

  it('is not clickable without history and without a fallback page', async () => {
    setHistoryBack(null)
    const wrapper = mountWidget({ ...cam, clickAction: 'back' })

    expect(wrapper.get('[data-testid="kamera-widget"]').classes()).not.toContain('cursor-pointer')
    await wrapper.get('img').trigger('click')

    expect(router.back).not.toHaveBeenCalled()
    expect(router.push).not.toHaveBeenCalled()
  })

  it('never navigates in the editor', async () => {
    setHistoryBack('/overview')
    const wrapper = mountWidget({ ...cam, clickAction: 'navigate', targetNodeId: 'big-cam' }, true)

    expect(wrapper.get('[data-testid="kamera-widget"]').classes()).not.toContain('cursor-pointer')
    await wrapper.get('img').trigger('click')

    expect(router.push).not.toHaveBeenCalled()
  })

  it('reloads the stream from the error overlay without navigating', async () => {
    const wrapper = mountWidget({ ...cam, clickAction: 'navigate', targetNodeId: 'big-cam' })
    await wrapper.get('img').trigger('error')

    await wrapper.get('[data-testid="kamera-reload"]').trigger('click')

    expect(router.push).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="kamera-reload"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
