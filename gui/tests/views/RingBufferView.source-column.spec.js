/**
 * Monitor column "Quelle" (#1472): adapter, raw address and optional name —
 * for persisted query entries, live pushes and old entries without origin.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

function makeEntry(overrides = {}) {
  return {
    id: 1,
    ts: '2026-12-21T10:00:00Z',
    datapoint_id: 'dp-1',
    name: 'Licht Küche',
    topic: 'dp/dp-1/value',
    old_value: false,
    new_value: true,
    source_adapter: 'KNX',
    quality: 'good',
    metadata_version: 1,
    metadata: {},
    ...overrides,
  }
}

// The " · " separator is CSS generated content, so the parts are joined here.
function sourceTexts(wrapper) {
  return wrapper
    .findAll('[data-testid="ringbuffer-source"]')
    .map((cell) => cell.findAll('[data-testid="ringbuffer-source-part"]').map((part) => part.text()).join(' · '))
}

describe('RingBufferView source column (#1472)', () => {
  beforeEach(() => {
    vi.resetModules()
  })

  afterEach(() => {
    vi.doUnmock('@/api/client')
    vi.doUnmock('@/stores/websocket')
  })

  it('titles the column "Quelle" and shows adapter, address and name of a persisted entry', async () => {
    const { mountRingBufferView, makeRingbufferApiMock, flushPromises } = await import('../helpers/mountRingBufferView.js')
    const source = { adapter: 'KNX', kind: 'knx_individual_address', address: '1.1.42', label: 'Taster Küche' }
    const ringbufferApi = makeRingbufferApiMock({
      queryV2: vi.fn().mockResolvedValue({ data: [makeEntry({ source, metadata: { source } })] }),
    })

    const { wrapper } = await mountRingBufferView({ ringbufferApi })
    await flushPromises()

    expect(wrapper.findAll('th').map((th) => th.text())).toContain('Quelle')
    expect(sourceTexts(wrapper)).toEqual(['KNX · 1.1.42 · Taster Küche'])
    const address = wrapper.findAll('[data-testid="ringbuffer-source-part"]')[1]
    expect(address.classes()).toContain('font-mono')
  })

  it('falls back to the adapter for old entries without origin', async () => {
    const { mountRingBufferView, makeRingbufferApiMock, flushPromises } = await import('../helpers/mountRingBufferView.js')
    const ringbufferApi = makeRingbufferApiMock({
      queryV2: vi.fn().mockResolvedValue({ data: [makeEntry()] }),
    })

    const { wrapper } = await mountRingBufferView({ ringbufferApi })
    await flushPromises()

    expect(sourceTexts(wrapper)).toEqual(['KNX'])
  })

  it('shows a live push with a local origin as local', async () => {
    const { mountRingBufferView, flushPromises } = await import('../helpers/mountRingBufferView.js')
    const { wrapper, emitLive } = await mountRingBufferView()

    emitLive(makeEntry({ id: 2, source: { adapter: 'KNX', kind: 'local' } }))
    await new Promise((r) => setTimeout(r, 100))
    await flushPromises()

    expect(sourceTexts(wrapper)).toEqual(['KNX · lokal'])
  })
})
