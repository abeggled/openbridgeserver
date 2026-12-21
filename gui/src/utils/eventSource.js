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
