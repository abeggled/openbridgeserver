import { describe, expect, it } from 'vitest'
import { httpApiBindingFields, httpApiCapabilities, httpApiDirection, httpApiParams } from '@/utils/httpApiProfile.js'

const PROFILE = {
  capabilities: {
    price: { kind: 'poll', label: 'Preis', description: 'aktuell', interval_s: 900 },
    open: { kind: 'command' },
  },
  binding_fields: {
    relay: { type: 'integer', options: [1, 2], default: 1, label: 'Relais', description: 'Nummer' },
    note: { required: false },
  },
}

describe('httpApiProfile', () => {
  it('lists the capabilities with their kind', () => {
    expect(httpApiCapabilities(PROFILE)).toEqual([
      { id: 'price', kind: 'poll', label: 'Preis', description: 'aktuell', interval: 900 },
      { id: 'open', kind: 'command', label: '', description: '', interval: null },
    ])
    expect(httpApiCapabilities(null)).toEqual([])
  })

  it('lists the binding fields with defaults', () => {
    expect(httpApiBindingFields(PROFILE)).toEqual([
      { name: 'relay', type: 'integer', required: true, default: 1, options: [1, 2], label: 'Relais', description: 'Nummer' },
      { name: 'note', type: 'string', required: false, default: null, options: null, label: '', description: '' },
    ])
    expect(httpApiBindingFields(undefined)).toEqual([])
  })

  it('derives the direction from the capability', () => {
    expect(httpApiDirection(PROFILE, 'price')).toBe('SOURCE')
    expect(httpApiDirection(PROFILE, 'open')).toBe('DEST')
    expect(httpApiDirection(PROFILE, 'gone')).toBeNull()
    expect(httpApiDirection(null, 'price')).toBeNull()
  })

  it('keeps only declared, filled parameters', () => {
    expect(httpApiParams(PROFILE, { relay: 2, note: '', other: 1 })).toEqual({ relay: 2 })
    expect(httpApiParams(PROFILE, { relay: NaN, note: null })).toEqual({})
    expect(httpApiParams(PROFILE, { note: 'x' })).toEqual({ note: 'x' })
    expect(httpApiParams(PROFILE, undefined)).toEqual({})
  })
})
