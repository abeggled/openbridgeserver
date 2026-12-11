// @vitest-environment jsdom
// Kamera-Widget mit echtem hlsPlayer: scheitert hls.js endgültig (z. B. Kamera auf
// fremdem Origin ohne CORS-Header), spielt das <video> den Stream nativ weiter,
// statt das Fehler-Overlay zu zeigen (#1480, Review-Befund zu PR #1483).
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { expect, it, vi } from 'vitest'
import Widget from './Widget.vue'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn() }),
  useRoute: () => reactive({ params: {}, fullPath: '/' }),
}))
vi.mock('@/stores/visu', () => ({
  useVisuStore: () => ({ getNode: () => undefined, getChildren: () => [], hasSessionToken: () => false, isLoggedIn: false }),
}))
vi.mock('hls.js', () => ({
  default: class {
    static isSupported = () => true
    static Events = { ERROR: 'error' }
    fail?: (event: string, data: object) => void
    on(_event: string, handler: (event: string, data: object) => void) {
      this.fail = handler
    }
    loadSource() {}
    attachMedia() {
      this.fail?.('error', { fatal: true, type: 'networkError', details: 'manifestLoadError' })
    }
    destroy() {}
  },
}))

it('uses native HLS if hls.js cannot fetch the manifest', async () => {
  const url = 'https://camera.example/live.m3u8'
  const native = vi.spyOn(HTMLMediaElement.prototype, 'canPlayType').mockReturnValue('maybe')
  const w = mount(Widget, {
    props: {
      config: { url, streamType: 'hls' },
      datapointId: null, value: null, statusValue: null, editorMode: false,
    },
    global: { mocks: { $t: (key: string) => key } },
  })
  try {
    await flushPromises()
    expect({
      src: w.get('video').attributes('src'),
      error: w.find('[data-testid="kamera-reload"]').exists(),
    }).toEqual({ src: url, error: false })
  } finally {
    w.unmount()
    native.mockRestore()
  }
})
