import { describe, expect, it } from 'vitest'
import { httpApiBindingFields, httpApiCapabilities, httpApiDirection, httpApiErrorText, httpApiParams } from '@/utils/httpApiProfile.js'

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

describe('httpApiErrorText (#1617, #1627)', () => {
  const known = { 'adapters.httpApi.sharing.error.hashMismatch': 'Prüfsumme passt nicht: {id}' }
  const t = (key, params = {}) => (known[key] ?? key).replace('{id}', params.id ?? '')
  const failure = detail => ({ response: { data: { detail } } })

  it('translates a known code with its parameters', () => {
    expect(httpApiErrorText(failure({ code: 'hashMismatch', message: 'm', params: { id: 'a/b' } }), t, 'fallback')).toBe('Prüfsumme passt nicht: a/b')
    expect(httpApiErrorText(failure({ code: 'hashMismatch', message: 'm' }), t, 'fallback')).toBe('Prüfsumme passt nicht: ')
  })

  it('falls back to the message of an unknown code', () => {
    expect(httpApiErrorText(failure({ code: 'other', message: 'Server sagt nein' }), t, 'fallback')).toBe('Server sagt nein')
  })

  it('joins validation errors and takes a plain text', () => {
    expect(httpApiErrorText(failure([{ msg: 'a' }, 'b']), t, 'fallback')).toBe('a; b')
    expect(httpApiErrorText(failure([]), t, 'fallback')).toBe('fallback')
    expect(httpApiErrorText(failure('Nicht gefunden'), t, 'fallback')).toBe('Nicht gefunden')
  })

  it('takes the fallback without a detail', () => {
    expect(httpApiErrorText(failure(''), t, 'fallback')).toBe('fallback')
    expect(httpApiErrorText(new Error('network'), t, 'fallback')).toBe('fallback')
    expect(httpApiErrorText(failure({ code: '' }), t, 'fallback')).toBe('fallback')
  })
})
