// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import KameraConfig from './Config.vue'

vi.mock('@/stores/visu', () => ({
  useVisuStore: () => ({
    treeLoaded: true,
    loadTree: vi.fn(),
    nodes: [],
    getNode: () => undefined,
  }),
}))

const messages: Record<string, string> = {
  'widgets.common.label': 'Label',
  'widgets.kamera.streamType': 'Stream type',
  'widgets.kamera.streamMjpeg': 'MJPEG',
  'widgets.kamera.streamSnapshot': 'Snapshot',
  'widgets.kamera.streamHls': 'HLS',
  'widgets.kamera.labelPlaceholder': 'e.g. entrance',
  'widgets.kamera.streamUrl': 'Stream URL',
  'widgets.kamera.refreshInterval': 'Refresh interval',
  'widgets.kamera.auth': 'Authentication',
  'widgets.kamera.authNone': 'None',
  'widgets.kamera.authBasic': 'Basic Auth',
  'widgets.kamera.authApiKey': 'API key',
  'widgets.kamera.username': 'Username',
  'widgets.kamera.password': 'Password',
  'widgets.kamera.apiKeyParam': 'Parameter name',
  'widgets.kamera.apiKey': 'API key value',
  'widgets.kamera.credentialWarning': 'Credential warning',
  'widgets.kamera.useProxy': 'Use proxy',
  'widgets.kamera.proxyMixedContentHint': 'proxy hint',
  'widgets.kamera.aspectRatio': 'Aspect ratio',
  'widgets.kamera.aspectSquare': 'Square',
  'widgets.kamera.aspectFree': 'Free',
  'widgets.kamera.objectFit': 'Object fit',
  'widgets.kamera.fitContain': 'Contain',
  'widgets.kamera.fitCover': 'Cover',
  'widgets.kamera.fitFill': 'Fill',
}

function mountConfig(modelValue: Record<string, unknown> | null | undefined = {}) {
  return mount(KameraConfig, {
    props: { modelValue },
    global: {
      mocks: { $t: (key: string) => messages[key] ?? key },
    },
  })
}

describe('Kamera Config.vue', () => {
  it('does not emit on mount', () => {
    const wrapper = mountConfig()
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
  })

  it('shows username/password fields when Basic Auth is selected', async () => {
    const wrapper = mountConfig()
    const selects = wrapper.findAll('select')
    await selects[2].setValue('basic')

    expect(wrapper.text()).toContain('Username')
    expect(wrapper.text()).toContain('Password')
    expect(wrapper.text()).not.toContain('Parameter name')
  })

  it('shows API key fields when API key auth is selected', async () => {
    const wrapper = mountConfig()
    const selects = wrapper.findAll('select')
    await selects[2].setValue('apikey')

    expect(wrapper.text()).toContain('Parameter name')
    expect(wrapper.text()).not.toContain('Username')
  })

  it('emits canonical authType after user selects Basic Auth', async () => {
    const wrapper = mountConfig()
    const selects = wrapper.findAll('select')
    await selects[2].setValue('basic')

    const emitted = wrapper.emitted('update:modelValue')
    expect(emitted).toHaveLength(1)
    expect((emitted![0][0] as Record<string, unknown>).authType).toBe('basic')
  })

  it('shows username/password fields when loaded with legacy full-text authType', () => {
    const wrapper = mountConfig({ authType: 'Basic Auth (Benutzername / Passwort)', url: 'http://cam/' })
    expect(wrapper.text()).toContain('Username')
    expect(wrapper.text()).toContain('Password')
  })

  it('normalizes legacy authType and emits canonical value on change', async () => {
    const wrapper = mountConfig({ authType: 'Basic Auth (Benutzername / Passwort)' })
    const inputs = wrapper.findAll('input')
    const usernameInput = inputs.find(i => i.attributes('type') === 'text' && i.attributes('autocomplete') === 'off')
    expect(usernameInput).toBeDefined()
    await usernameInput!.setValue('admin')

    const emitted = wrapper.emitted('update:modelValue')
    expect(emitted).toBeTruthy()
    const payload = (emitted![emitted!.length - 1][0] as Record<string, unknown>)
    expect(payload.authType).toBe('basic')
  })

  it('handles null modelValue without crashing', () => {
    expect(() => mountConfig(null)).not.toThrow()
  })

  it('handles undefined modelValue without crashing', () => {
    expect(() => mountConfig(undefined)).not.toThrow()
  })

  it('shows refresh interval only for snapshot stream type', async () => {
    const wrapper = mountConfig()
    expect(wrapper.text()).not.toContain('Refresh interval')

    const selects = wrapper.findAll('select')
    await selects[1].setValue('snapshot')
    expect(wrapper.text()).toContain('Refresh interval')
  })

  it('emits full config with all required fields', async () => {
    const wrapper = mountConfig({ url: 'http://cam/', authType: 'none' })
    const urlInput = wrapper.find('input[type="text"]:not([autocomplete])')
    await urlInput.setValue('http://newcam/')

    const emitted = wrapper.emitted('update:modelValue')
    expect(emitted).toBeTruthy()
    const payload = emitted![emitted!.length - 1][0] as Record<string, unknown>
    expect(payload).toMatchObject({
      authType: 'none',
      streamType: 'mjpeg',
      apiKeyParam: 'token',
      refreshInterval: 5,
      aspectRatio: '16/9',
      objectFit: 'contain',
      useProxy: false,
    })
  })

  describe('HLS through the proxy (#1480)', () => {
    const hint = '[data-testid="kamera-hls-proxy-hint"]'

    it('warns when HLS is combined with the proxy', () => {
      const wrapper = mountConfig({ url: 'http://cam/live.m3u8', streamType: 'hls', useProxy: true })
      expect(wrapper.get(hint).text()).toBe('widgets.kamera.hlsProxyUnsupported')
    })

    it('does not warn for HLS without proxy', () => {
      const wrapper = mountConfig({ url: 'http://cam/live.m3u8', streamType: 'hls', useProxy: false })
      expect(wrapper.find(hint).exists()).toBe(false)
    })

    it('does not warn for other stream types through the proxy', () => {
      const wrapper = mountConfig({ url: 'http://cam/stream', streamType: 'mjpeg', useProxy: true })
      expect(wrapper.find(hint).exists()).toBe(false)
    })
  })

  describe('credentials stay on the server (#1504)', () => {
    const proxyBox = '#cam-proxy'
    const credentialHint = '[data-testid="kamera-credentials-proxy-hint"]'
    const hlsCredentialHint = '[data-testid="kamera-hls-credentials-hint"]'

    it.each([
      ['basic', { authType: 'basic', username: 'admin', password: '[redacted]' }],
      ['api key', { authType: 'apikey', apiKeyParam: 'token', apiKeyValue: '[redacted]' }],
    ])('shows the proxy as forced for %s credentials without changing the config', (_name, auth) => {
      const wrapper = mountConfig({ url: 'http://cam/stream', useProxy: false, ...auth })
      const box = wrapper.get(proxyBox).element as HTMLInputElement

      expect(box.checked).toBe(true)
      expect(box.disabled).toBe(true)
      expect(wrapper.get(credentialHint).text()).toBe('Credential warning')
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    })

    it('leaves the proxy optional without credentials and emits the choice', async () => {
      const wrapper = mountConfig({ url: 'http://cam/stream', authType: 'basic', username: '', useProxy: false })
      const box = wrapper.get(proxyBox)

      expect((box.element as HTMLInputElement).disabled).toBe(false)
      expect(wrapper.find(credentialHint).exists()).toBe(false)
      await box.setValue(true)
      const emitted = wrapper.emitted('update:modelValue') ?? []
      expect((emitted[emitted.length - 1]?.[0] as Record<string, unknown>).useProxy).toBe(true)
    })

    it('replaces the proxy hint with the credential hint for HLS', () => {
      const wrapper = mountConfig({
        url: 'http://cam/live.m3u8', streamType: 'hls', useProxy: true, authType: 'basic', username: 'admin',
      })
      expect(wrapper.get(hlsCredentialHint).text()).toBe('widgets.kamera.hlsCredentialsUnsupported')
      expect(wrapper.find('[data-testid="kamera-hls-proxy-hint"]').exists()).toBe(false)
    })

    it('shows no HLS credential hint for other stream types', () => {
      const wrapper = mountConfig({ url: 'http://cam/stream', streamType: 'mjpeg', authType: 'basic', username: 'admin' })
      expect(wrapper.find(hlsCredentialHint).exists()).toBe(false)
    })
  })

  describe('click action', () => {
    function lastPayload(wrapper: ReturnType<typeof mountConfig>) {
      const emitted = wrapper.emitted('update:modelValue') ?? []
      return emitted[emitted.length - 1][0] as Record<string, unknown>
    }

    it('defaults to no action and hides the page picker', () => {
      const wrapper = mountConfig()
      const select = wrapper.get('[data-testid="kamera-config-click-action"]')
      expect((select.element as HTMLSelectElement).value).toBe('none')
      expect(wrapper.text()).toContain('widgets.kamera.clickAction')
      expect(wrapper.find('[data-testid="kamera-config-click-target"]').exists()).toBe(false)
    })

    it('shows the target page picker for "open page" and emits the action', async () => {
      const wrapper = mountConfig()
      await wrapper.get('[data-testid="kamera-config-click-action"]').setValue('navigate')

      const target = wrapper.get('[data-testid="kamera-config-click-target"]')
      expect(target.text()).toContain('widgets.kamera.clickTargetPage')
      expect(target.text()).not.toContain('widgets.kamera.clickFallbackHint')
      expect(lastPayload(wrapper)).toMatchObject({ clickAction: 'navigate', targetNodeId: '' })
    })

    it('labels the picker as optional fallback for "back"', async () => {
      const wrapper = mountConfig({ clickAction: 'back' })
      const target = wrapper.get('[data-testid="kamera-config-click-target"]')
      expect(target.text()).toContain('widgets.kamera.clickFallbackPage')
      expect(target.text()).toContain('widgets.kamera.clickFallbackHint')
    })

    it('loads a stored target page and emits it with the config', async () => {
      const wrapper = mountConfig({ clickAction: 'navigate', targetNodeId: 'big-cam' })
      await wrapper.get('[data-testid="kamera-config-click-action"]').setValue('back')

      expect(lastPayload(wrapper)).toMatchObject({ clickAction: 'back', targetNodeId: 'big-cam' })
    })

    it('drops the target page when the action is set to "nothing"', async () => {
      const wrapper = mountConfig({ clickAction: 'navigate', targetNodeId: 'big-cam' })
      const select = wrapper.get('[data-testid="kamera-config-click-action"]')

      await select.setValue('none')
      expect(lastPayload(wrapper)).toMatchObject({ clickAction: 'none', targetNodeId: '' })

      // Later switching to "back" must not bring the hidden page back as fallback.
      await select.setValue('back')
      expect(lastPayload(wrapper)).toMatchObject({ clickAction: 'back', targetNodeId: '' })
    })

    it('ignores a target page stored together with "nothing"', async () => {
      const wrapper = mountConfig({ clickAction: 'none', targetNodeId: 'big-cam' })
      await wrapper.get('[data-testid="kamera-config-click-action"]').setValue('back')

      expect(lastPayload(wrapper)).toMatchObject({ clickAction: 'back', targetNodeId: '' })
    })

    it('emits the page chosen in the picker', async () => {
      const wrapper = mountConfig({ clickAction: 'navigate' })
      wrapper.findComponent({ name: 'PagePicker' }).vm.$emit('update:modelValue', 'big-cam')
      await wrapper.vm.$nextTick()

      expect(lastPayload(wrapper)).toMatchObject({ clickAction: 'navigate', targetNodeId: 'big-cam' })
    })
  })
})
