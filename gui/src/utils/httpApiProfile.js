// Read-only views of an HTTP_API profile for the Admin GUI (#1615).
// The server validates the profile; these helpers only list what it declares.

export function httpApiCapabilities(profile) {
  return Object.entries(profile?.capabilities ?? {}).map(([id, cap]) => ({
    id,
    kind: cap?.kind === 'command' ? 'command' : 'poll',
    label: cap?.label ?? '',
    description: cap?.description ?? '',
    interval: cap?.interval_s ?? null,
  }))
}

export function httpApiBindingFields(profile) {
  return Object.entries(profile?.binding_fields ?? {}).map(([name, spec]) => ({
    name,
    type: spec?.type ?? 'string',
    required: spec?.required !== false,
    default: spec?.default ?? null,
    options: Array.isArray(spec?.options) ? spec.options : null,
    label: spec?.label ?? '',
    description: spec?.description ?? '',
  }))
}

// The direction a capability implies: a poll reads, a command writes.
export function httpApiDirection(profile, capabilityId) {
  const cap = profile?.capabilities?.[capabilityId]
  if (!cap) return null
  return cap.kind === 'command' ? 'DEST' : 'SOURCE'
}

// Binding parameters as the server expects them: only declared fields, empty ones left out.
export function httpApiParams(profile, params) {
  const out = {}
  for (const field of httpApiBindingFields(profile)) {
    const value = params?.[field.name]
    if (value === undefined || value === null || value === '' || Number.isNaN(value)) continue
    out[field.name] = value
  }
  return out
}
