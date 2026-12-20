// KNX health and bus diagnostics (#1474): pure helpers that return locale keys
// and badge variants. Translation happens at the call site.

const PASSIVE_VARIANTS = { unknown: 'default', seen: 'success', stale: 'warning' }
const ACTIVE_VARIANTS = {
  unknown: 'default',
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
  not_exposed: 'default',
  unavailable: 'default',
}

export function passiveStateKey(state) {
  return `knxHealth.passive.${PASSIVE_VARIANTS[state] ? state : 'unknown'}`
}

export function passiveStateVariant(state) {
  return PASSIVE_VARIANTS[state] ?? 'default'
}

export function activeStateKey(state) {
  return `knxHealth.active.${ACTIVE_VARIANTS[state] ? state : 'unknown'}`
}

// A group address is a function, not a device: its states read "delivers values", not "reachable".
export function gaStateKey(state) {
  return `knxHealth.gaState.${ACTIVE_VARIANTS[state] ? state : 'unknown'}`
}

export function activeStateVariant(state) {
  return ACTIVE_VARIANTS[state] ?? 'default'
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

// Event params with the check states translated: group address events use the group address wording.
export function translatedEventParams(event, t) {
  const params = { ...(event.params || {}) }
  const stateKey = String(event.kind || '').startsWith('ga_') ? gaStateKey : activeStateKey
  for (const name of ['previous', 'current']) {
    if (params[name]) params[name] = t(stateKey(params[name]))
  }
  return params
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
  return AVAILABILITY_VARIANTS[availability] ?? 'default'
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
