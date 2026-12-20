import { describe, it, expect } from 'vitest'
import {
  activeStateKey,
  activeStateVariant,
  availabilityKey,
  availabilityVariant,
  capabilityKey,
  causeKey,
  depthKey,
  eventKey,
  eventVariant,
  methodKey,
  passiveStateKey,
  passiveStateVariant,
  ratioPercent,
} from '@/utils/knxHealth'

describe('knxHealth utils (#1474)', () => {
  it('maps passive states and falls back to unknown', () => {
    expect(passiveStateKey('stale')).toBe('knxHealth.passive.stale')
    expect(passiveStateKey('bogus')).toBe('knxHealth.passive.unknown')
    expect(passiveStateVariant('seen')).toBe('success')
    expect(passiveStateVariant('bogus')).toBe('muted')
  })

  it('maps active states and falls back to unknown', () => {
    expect(activeStateKey('unreachable')).toBe('knxHealth.active.unreachable')
    expect(activeStateKey(undefined)).toBe('knxHealth.active.unknown')
    expect(activeStateVariant('unreachable')).toBe('danger')
    expect(activeStateVariant('bogus')).toBe('muted')
  })

  it('builds keys for methods, causes, events, capabilities and depth', () => {
    expect(methodKey('pa_check')).toBe('knxHealth.method.pa_check')
    expect(methodKey(null)).toBe('knxHealth.method.none')
    expect(causeKey('noResponse')).toBe('knxHealth.cause.noResponse')
    expect(causeKey('')).toBe('knxHealth.cause.ok')
    expect(eventKey('connection_lost')).toBe('knxHealth.events.connection_lost')
    expect(capabilityKey('frames')).toBe('knxHealth.capability.frames')
    expect(depthKey('cemi')).toBe('knxHealth.depth.cemi')
    expect(depthKey(undefined)).toBe('knxHealth.depth.telegram')
    expect(availabilityKey('limited')).toBe('knxHealth.availability.limited')
  })

  it('maps severities and availabilities to badge variants', () => {
    expect(eventVariant('error')).toBe('danger')
    expect(eventVariant('warning')).toBe('warning')
    expect(eventVariant('info')).toBe('info')
    expect(availabilityVariant('available')).toBe('success')
    expect(availabilityVariant('interface_dependent')).toBe('info')
    expect(availabilityVariant('bogus')).toBe('muted')
  })

  it('formats ratios as percent', () => {
    expect(ratioPercent(0.2534)).toBe(25.3)
    expect(ratioPercent(null)).toBeNull()
    expect(ratioPercent(undefined)).toBeNull()
    expect(ratioPercent('x')).toBeNull()
  })
})
