import { describe, it, expect } from 'vitest'
import { ORIGIN_LOCAL, eventSource, eventSourceParts, normalizeSourceAddress, parseSourceList, sourceMatches } from '@/utils/eventSource'

const KNX_SOURCE = { adapter: 'KNX', kind: 'knx_individual_address', address: '1.1.42', label: 'Taster Küche' }

describe('eventSource (#1472)', () => {
  it('reads the top-level source of query and live entries', () => {
    expect(eventSource({ source_adapter: 'KNX', source: KNX_SOURCE })).toEqual(KNX_SOURCE)
  })

  it('falls back to metadata.source when the top-level source is missing', () => {
    expect(eventSource({ source_adapter: 'KNX', metadata: { source: KNX_SOURCE } })).toEqual(KNX_SOURCE)
  })

  it('falls back to source_adapter for old entries', () => {
    expect(eventSource({ source_adapter: 'KNX', metadata: {} })).toEqual({ adapter: 'KNX', kind: null, address: null, label: null })
    expect(eventSource({ source_adapter: 'KNX', source: 'KNX' })).toEqual({ adapter: 'KNX', kind: null, address: null, label: null })
    expect(eventSource({ source_adapter: 'API', source: { adapter: '' } }).adapter).toBe('API')
  })

  it('ignores empty and non-text fields', () => {
    expect(eventSource({ source: { adapter: 'KNX', kind: '', address: 42, label: null } }))
      .toEqual({ adapter: 'KNX', kind: null, address: null, label: null })
  })

  it('handles a missing entry', () => {
    expect(eventSource(undefined)).toEqual({ adapter: null, kind: null, address: null, label: null })
  })
})

describe('eventSourceParts (#1472)', () => {
  it('shows adapter, raw address and name', () => {
    expect(eventSourceParts({ source: KNX_SOURCE })).toEqual([
      { text: 'KNX' },
      { text: '1.1.42', mono: true },
      { text: 'Taster Küche' },
    ])
  })

  it('keeps the raw address visible without a name', () => {
    expect(eventSourceParts({ source: { adapter: 'KNX', kind: 'knx_individual_address', address: '1.1.42' } }))
      .toEqual([{ text: 'KNX' }, { text: '1.1.42', mono: true }])
  })

  it('marks a local origin with a locale key instead of an address', () => {
    expect(eventSourceParts({ source: { adapter: 'KNX', kind: ORIGIN_LOCAL, address: '1.1.255' } }))
      .toEqual([{ text: 'KNX' }, { key: 'ringbuffer.sourceLocal' }])
  })

  it('shows only the adapter for entries without an origin', () => {
    expect(eventSourceParts({ source_adapter: 'KNX' })).toEqual([{ text: 'KNX' }])
  })

  it('shows a dash when nothing is known', () => {
    expect(eventSourceParts({})).toEqual([{ text: '-' }])
  })
})

describe('source filter helpers (#1472)', () => {
  it('normalizes a KNX PA to its stored form and lower-cases everything else', () => {
    expect(normalizeSourceAddress(' 01.01.042 ')).toBe('1.1.42')
    expect(normalizeSourceAddress('Sensor.Temp')).toBe('sensor.temp')
    // Not a valid PA (part out of range / not three parts / not digits): kept as text.
    expect(normalizeSourceAddress('16.1.1')).toBe('16.1.1')
    expect(normalizeSourceAddress('1.1')).toBe('1.1')
    expect(normalizeSourceAddress('1.a.1')).toBe('1.a.1')
    expect(normalizeSourceAddress(null)).toBe('')
  })

  it('splits comma-separated input and drops empty items', () => {
    expect(parseSourceList(' 1.1.42 , ,sensor.temp,')).toEqual(['1.1.42', 'sensor.temp'])
    expect(parseSourceList(undefined)).toEqual([])
  })

  it('matches only an entry with a concrete address', () => {
    expect(sourceMatches({ source: KNX_SOURCE }, ['01.1.42'])).toBe(true)
    expect(sourceMatches({ source: KNX_SOURCE }, ['1.1.43'])).toBe(false)
    expect(sourceMatches({ source_adapter: 'KNX' }, ['1.1.42'])).toBe(false)
  })
})
