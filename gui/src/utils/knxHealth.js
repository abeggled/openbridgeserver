// KNX health and bus diagnostics (#1474): pure helpers that return locale keys
// and badge variants. Translation happens at the call site.

const PASSIVE_VARIANTS = { unknown: 'muted', seen: 'success', stale: 'warning' }
const ACTIVE_VARIANTS = {
  unknown: 'muted',
  reachable: 'success',
  suspect: 'warning',
  unreachable: 'danger',
  blocked: 'default',
  unsupported: 'default',
}
const AVAILABILITY_VARIANTS = {
  available: 'success',
  limited: 'warning',
  interface_dependent: 'info',
  not_exposed: 'muted',
  unavailable: 'muted',
}

export function passiveStateKey(state) {
  return `knxHealth.passive.${PASSIVE_VARIANTS[state] ? state : 'unknown'}`
}

export function passiveStateVariant(state) {
  return PASSIVE_VARIANTS[state] ?? 'muted'
}

export function activeStateKey(state) {
  return `knxHealth.active.${ACTIVE_VARIANTS[state] ? state : 'unknown'}`
}

export function activeStateVariant(state) {
  return ACTIVE_VARIANTS[state] ?? 'muted'
}

export function methodKey(method) {
  return `knxHealth.method.${method || 'none'}`
}

export function causeKey(code) {
  return `knxHealth.cause.${code || 'ok'}`
}

export function eventKey(kind) {
  return `knxHealth.events.${kind}`
}

export function eventVariant(severity) {
  if (severity === 'error') return 'danger'
  if (severity === 'warning') return 'warning'
  return 'info'
}

export function availabilityKey(availability) {
  return `knxHealth.availability.${availability}`
}

export function availabilityVariant(availability) {
  return AVAILABILITY_VARIANTS[availability] ?? 'muted'
}

export function capabilityKey(key) {
  return `knxHealth.capability.${key}`
}

export function depthKey(depth) {
  return `knxHealth.depth.${depth || 'telegram'}`
}

// Repeat ratio as a percentage text, or null when nothing was observed.
export function ratioPercent(ratio) {
  if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) return null
  return Math.round(Number(ratio) * 1000) / 10
}
