/**
 * Concrete source of a Monitor entry (#1472).
 *
 * The backend delivers `source` = { adapter, kind?, address?, label? } for both
 * the persisted query and the live `ringbuffer_entry` push; it is mirrored in
 * `metadata.source`. Entries recorded before #1472, or by producers that know
 * no concrete origin, carry only the adapter — then the Monitor shows the
 * adapter type alone, as before.
 */

/** Kind of an origin this OBS instance sent itself (mirrors `ORIGIN_LOCAL`). */
export const ORIGIN_LOCAL = 'local'

function text(value) {
  return typeof value === 'string' && value !== '' ? value : null
}

export function eventSource(entry) {
  const stored = entry?.source ?? entry?.metadata?.source
  const source = stored && typeof stored === 'object' ? stored : {}
  return {
    adapter: text(source.adapter) ?? text(entry?.source_adapter),
    kind: text(source.kind),
    address: text(source.address),
    label: text(source.label),
  }
}

/** Kind of an origin given by a KNX individual address (mirrors `ORIGIN_KNX_INDIVIDUAL_ADDRESS`). */
export const ORIGIN_KNX_INDIVIDUAL_ADDRESS = 'knx_individual_address'

const PA_LIMITS = [15, 15, 255]

/** A KNX individual address in its stored form (`01.01.042` → `1.1.42`), else null. */
export function normalizeIndividualAddress(value) {
  const parts = String(value ?? '').trim().split('.')
  const isPa =
    parts.length === PA_LIMITS.length &&
    parts.every((part, i) => /^[0-9]+$/.test(part) && Number(part) <= PA_LIMITS[i])
  return isPa ? parts.map(Number).join('.') : null
}

/**
 * Match keys of one source filter value — mirrors the backend's
 * `normalize_source_address_filters`: the value as typed, lower-case, and for
 * a value that reads as a KNX individual address also its stored form, which
 * only KNX sources compare against.
 */
export function sourceFilterKeys(value) {
  // Kept as typed, surrounding spaces included: an MQTT topic may carry them.
  const text = String(value ?? '')
  if (!text.trim()) return []
  const pa = normalizeIndividualAddress(text)
  return pa ? [`raw:${text.toLowerCase()}`, `pa:${pa}`] : [`raw:${text.toLowerCase()}`]
}

/** Match key of an entry's source (backend `source_match_key`), or null without an address. */
export function sourceMatchKey(entry) {
  const { kind, address } = eventSource(entry)
  if (!address) return null
  return `${kind === ORIGIN_KNX_INDIVIDUAL_ADDRESS ? 'pa' : 'raw'}:${address.toLowerCase()}`
}

/**
 * Source addresses of the editor's fields, blank ones dropped. Each address is
 * kept as typed: a topic may contain a comma or begin/end with a space.
 */
export function cleanSourceList(values) {
  return (Array.isArray(values) ? values : []).filter((value) => typeof value === 'string' && value.trim() !== '')
}

/** True when the entry's concrete source address is one of `addresses`. */
export function sourceMatches(entry, addresses) {
  const key = sourceMatchKey(entry)
  return key !== null && addresses.some((address) => sourceFilterKeys(address).includes(key))
}

/**
 * Display parts in order: adapter, then the raw address (or the local marker,
 * as a locale key the caller translates), then the optional name. The raw
 * address always stays visible next to a resolved name. An entry without any
 * source shows a single dash.
 */
export function eventSourceParts(entry) {
  const source = eventSource(entry)
  const parts = []
  if (source.adapter) parts.push({ text: source.adapter })
  if (source.kind === ORIGIN_LOCAL) parts.push({ key: 'ringbuffer.sourceLocal' })
  else if (source.address) parts.push({ text: source.address, mono: true })
  if (source.label) parts.push({ text: source.label })
  return parts.length ? parts : [{ text: '-' }]
}
