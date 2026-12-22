import { describe, it, expect } from 'vitest'
import {
  ORIGIN_LOCAL,
  eventSource,
  eventSourceParts,
  normalizeIndividualAddress,
  cleanSourceList,
  sourceFilterKeys,
  sourceMatchKey,
  sourceMatches,
} from '@/utils/eventSource'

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
  it('brings a KNX PA into its stored form and rejects anything else', () => {
    expect(normalizeIndividualAddress(' 01.01.042 ')).toBe('1.1.42')
    // Not a valid PA (part out of range / not three parts / not digits).
    expect(normalizeIndividualAddress('16.1.1')).toBeNull()
    expect(normalizeIndividualAddress('1.1')).toBeNull()
    expect(normalizeIndividualAddress('1.a.1')).toBeNull()
    expect(normalizeIndividualAddress(null)).toBeNull()
  })

  it('keys a filter value as typed, plus its PA form when it reads as one', () => {
    // Surrounding spaces stay in the raw key; only the PA reading ignores them.
    expect(sourceFilterKeys(' 01.01.042 ')).toEqual(['raw: 01.01.042 ', 'pa:1.1.42'])
    expect(sourceFilterKeys('Haus/KÜCHE')).toEqual(['raw:haus/küche'])
    expect(sourceFilterKeys('  ')).toEqual([])
    expect(sourceFilterKeys(undefined)).toEqual([])
  })

  it('keys a stored source by its kind', () => {
    expect(sourceMatchKey({ source: KNX_SOURCE })).toBe('pa:1.1.42')
    expect(sourceMatchKey({ source: { adapter: 'MQTT', kind: 'mqtt_topic', address: 'Haus/KÜCHE' } })).toBe('raw:haus/küche')
    expect(sourceMatchKey({ source_adapter: 'MQTT' })).toBeNull()
  })

  it('keeps each source as typed and drops blank or non-text items', () => {
    expect(cleanSourceList(['1.1.42', 'site/a,b', '  ', '', 'site/a ', null])).toEqual(['1.1.42', 'site/a,b', 'site/a '])
    expect(cleanSourceList(undefined)).toEqual([])
  })

  it('matches only an entry with a concrete address', () => {
    expect(sourceMatches({ source: KNX_SOURCE }, ['01.1.42'])).toBe(true)
    expect(sourceMatches({ source: KNX_SOURCE }, ['1.1.43'])).toBe(false)
    expect(sourceMatches({ source_adapter: 'KNX' }, ['1.1.42'])).toBe(false)
  })

  it('compares a non-ASCII upper-case topic case-insensitively', () => {
    const entry = { source: { adapter: 'MQTT', kind: 'mqtt_topic', address: 'Haus/KÜCHE/Temperatur' } }
    expect(sourceMatches(entry, ['Haus/KÜCHE/Temperatur'])).toBe(true)
    expect(sourceMatches(entry, ['haus/küche/temperatur'])).toBe(true)
  })

  it('tells a topic with a trailing space apart from the one without', () => {
    const spaced = { source: { adapter: 'MQTT', kind: 'mqtt_topic', address: 'site/a ' } }
    const plain = { source: { adapter: 'MQTT', kind: 'mqtt_topic', address: 'site/a' } }
    expect(sourceMatches(spaced, ['site/a '])).toBe(true)
    expect(sourceMatches(plain, ['site/a '])).toBe(false)
    expect(sourceMatches(spaced, ['site/a'])).toBe(false)
  })

  it('applies the PA form only to KNX sources, keeping leading zeros for others', () => {
    const topic = { source: { adapter: 'MQTT', kind: 'mqtt_topic', address: '01.01.042' } }
    expect(sourceMatches(topic, ['01.01.042'])).toBe(true)
    expect(sourceMatches(topic, ['1.1.42'])).toBe(false)
    expect(sourceMatches({ source: KNX_SOURCE }, ['01.01.042'])).toBe(true)
  })
})
