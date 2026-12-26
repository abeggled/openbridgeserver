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

// The text of a failed sharing or catalog request (#1617, #1627): a known code under
// adapters.httpApi.sharing.error, else the server's message, else the fallback key.
export function httpApiErrorText(e, t, fallbackKey) {
  const detail = e?.response?.data?.detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail) && detail.code) {
    const key = `adapters.httpApi.sharing.error.${detail.code}`
    const text = t(key, detail.params || {})
    return text === key ? detail.message : text
  }
  if (Array.isArray(detail)) return detail.map(d => d?.msg ?? String(d)).join('; ') || t(fallbackKey)
  return typeof detail === 'string' && detail ? detail : t(fallbackKey)
}
