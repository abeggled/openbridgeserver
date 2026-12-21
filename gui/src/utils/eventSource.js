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

const PA_LIMITS = [15, 15, 255]

/**
 * Match form of a source filter value — mirrors the backend's
 * `normalize_source_address_filters`: trimmed, lower-case, and a KNX
 * individual address typed with leading zeros (`01.01.042`) in its stored form.
 */
export function normalizeSourceAddress(value) {
  const text = String(value ?? '').trim()
  const parts = text.split('.')
  const isPa =
    parts.length === PA_LIMITS.length &&
    parts.every((part, i) => /^[0-9]+$/.test(part) && Number(part) <= PA_LIMITS[i])
  return (isPa ? parts.map(Number).join('.') : text).toLowerCase()
}

/** Comma-separated input → list of source addresses, empty items dropped. */
export function parseSourceList(text) {
  return String(text ?? '')
    .split(',')
    .map((value) => value.trim())
    .filter(Boolean)
}

/** True when the entry's concrete source address is one of `addresses`. */
export function sourceMatches(entry, addresses) {
  const address = eventSource(entry).address
  if (!address) return false
  const wanted = addresses.map(normalizeSourceAddress)
  return wanted.includes(address.toLowerCase())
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
