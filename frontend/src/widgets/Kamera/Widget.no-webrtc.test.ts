// @vitest-environment jsdom
// Widget-Ebene: ohne RTCPeerConnection fällt „Auto“ direkt auf MSE zurück (#1479 Review).
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { cameraStreams } from '@/api/client'
import Widget from './Widget.vue'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), back: vi.fn() }),
  useRoute: () => ({ params: { id: 'overview' }, fullPath: '/overview' }),
}))
vi.mock('@/stores/visu', () => ({
  useVisuStore: () => ({ getNode: () => undefined, getChildren: () => [], isLoggedIn: false }),
}))
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('tries MSE when WebRTC is unavailable', async () => {
  vi.stubGlobal('RTCPeerConnection', undefined)
  const mse = vi.spyOn(cameraStreams, 'streamInfo')
    .mockResolvedValue({ mse_mode: 'direct', mse_direct_url: null })
  const w = mount(Widget, {
    props: {
      config: { source: 'go2rtc', streamInstanceId: 'g2', tileSrc: 'front' },
      datapointId: null, value: null, statusValue: null, editorMode: false, pageId: 'overview',
    },
    global: { mocks: { $t: (key: string) => key } },
  })
  try {
    await flushPromises()
    expect(mse).toHaveBeenCalledWith('g2', 'front', expect.objectContaining({ pageId: 'overview' }))
  } finally {
    w.unmount()
  }
})
