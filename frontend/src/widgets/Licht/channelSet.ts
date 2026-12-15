import { onUnmounted, ref, shallowRef, watch, type Ref } from 'vue'

/**
 * State shared by every Licht widget that drives the same colour channels (#1373).
 *
 * - `lastColor`: the last colour > 0, restored on "on". Also kept in localStorage, so
 *   it survives a reload.
 * - `pendingTarget`: the colour a widget is writing channel by channel. The channels
 *   acknowledge it one at a time; every widget on the same channels has to know it, so
 *   none of them takes an intermediate mix for the user's colour.
 * - `currentAction`: the latest colour pick or switch action on these channels, by any
 *   widget. An older action that finishes late must not remember its colour over it.
 */
export interface ChannelSet {
  lastColor: Ref<number[] | null>
  pendingTarget: number[] | null
  currentAction: number
}

interface Entry extends ChannelSet {
  users: number
}

const sets = new Map<string, Entry>()

function load(key: string, size: number): number[] | null {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) ?? 'null')
    return Array.isArray(parsed) && parsed.length === size && parsed.every(v => typeof v === 'number')
      ? parsed
      : null
  } catch {
    return null
  }
}

function acquire(key: string, size: number): Entry {
  let entry = sets.get(key)
  if (!entry) {
    entry = { lastColor: ref(load(key, size)), pendingTarget: null, currentAction: 0, users: 0 }
    sets.set(key, entry)
  }
  entry.users++
  return entry
}

function release(key: string) {
  // Only called for a key this widget acquired, so the entry exists.
  const entry = sets.get(key) as Entry
  entry.users--
  // Nobody drives these channels any more: the next widget loads them again.
  if (entry.users <= 0) sets.delete(key)
}

/** The shared state of the channel set `key` (with `size` channels) for this widget. */
export function useChannelSet(key: () => string, size: () => number): () => ChannelSet {
  let current = key()
  const state = shallowRef<Entry>(acquire(current, size()))
  watch(key, next => {
    release(current)
    current = next
    state.value = acquire(next, size())
  })
  onUnmounted(() => release(current))
  return () => state.value
}

/** Remembers `values` as the last colour of `set`, unless they are all 0. */
export function rememberColor(key: string, set: ChannelSet, values: number[]) {
  if (!values.some(v => v > 0)) return
  set.lastColor.value = values
  try { localStorage.setItem(key, JSON.stringify(values)) } catch { /* storage unavailable */ }
}

// Unique across all channel sets, so an action never matches the one of another set.
let actionCounter = 0

/** Starts a new action on `set`; every older action on it, from any widget, is superseded. */
export function startAction(set: ChannelSet): number {
  set.currentAction = ++actionCounter
  return set.currentAction
}
