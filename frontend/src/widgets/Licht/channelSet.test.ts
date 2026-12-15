// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'
import { rememberColor, startAction, useChannelSet, type ChannelSet } from './channelSet'

const KEY = 'obs.licht.lastColor:r|g|b'
const OTHER = 'obs.licht.lastColor:x|y|z'

/** Mounts a component that uses the channel set behind `key`; exposes the state getter. */
function mountUser(key: () => string, size = 3) {
  let getState!: () => ChannelSet
  const wrapper = mount(defineComponent({
    setup() {
      getState = useChannelSet(key, () => size)
      return () => h('div')
    },
  }))
  return { wrapper, state: () => getState() }
}

beforeEach(() => localStorage.clear())
afterEach(() => vi.restoreAllMocks())

describe('Licht channel set (#1373)', () => {
  it('shares the last colour and the pending target between users of the same channels', () => {
    const a = mountUser(() => KEY)
    const b = mountUser(() => KEY)
    try {
      rememberColor(KEY, a.state(), [255, 0, 0])
      a.state().pendingTarget = [255, 0, 0]

      expect(b.state()).toBe(a.state())
      expect(b.state().lastColor.value).toEqual([255, 0, 0])
      expect(b.state().pendingTarget).toEqual([255, 0, 0])
      expect(JSON.parse(localStorage.getItem(KEY) ?? 'null')).toEqual([255, 0, 0])
    } finally {
      a.wrapper.unmount()
      b.wrapper.unmount()
    }
  })

  it('keeps the state while one user remains and drops it after the last one', () => {
    const a = mountUser(() => KEY)
    const b = mountUser(() => KEY)
    a.state().pendingTarget = [1, 2, 3]
    a.wrapper.unmount()
    expect(b.state().pendingTarget).toEqual([1, 2, 3])
    b.wrapper.unmount()

    // A new user starts fresh and loads the last colour from storage again.
    localStorage.setItem(KEY, JSON.stringify([9, 8, 7]))
    const c = mountUser(() => KEY)
    try {
      expect(c.state().pendingTarget).toBeNull()
      expect(c.state().lastColor.value).toEqual([9, 8, 7])
    } finally {
      c.wrapper.unmount()
    }
  })

  it('moves to the new channel set when the channels change', async () => {
    localStorage.setItem(OTHER, JSON.stringify([0, 0, 50]))
    const key = ref(KEY)
    const a = mountUser(() => key.value)
    const b = mountUser(() => KEY)
    try {
      const before = a.state()
      key.value = OTHER
      await nextTick()

      expect(a.state()).not.toBe(before)
      expect(a.state().lastColor.value).toEqual([0, 0, 50])
      // The other user still holds the old set.
      expect(b.state()).toBe(before)
    } finally {
      a.wrapper.unmount()
      b.wrapper.unmount()
    }
  })

  it.each([
    ['wrong length', JSON.stringify([1, 2])],
    ['no numbers', JSON.stringify(['a', 'b', 'c'])],
    ['no array', JSON.stringify({ r: 1 })],
    ['broken JSON', '{'],
  ])('ignores a stored colour with %s', (_name, raw) => {
    localStorage.setItem(KEY, raw)
    const a = mountUser(() => KEY)
    try {
      expect(a.state().lastColor.value).toBeNull()
    } finally {
      a.wrapper.unmount()
    }
  })

  it('does not remember black and keeps the colour when storage is unavailable', () => {
    const a = mountUser(() => KEY)
    try {
      rememberColor(KEY, a.state(), [0, 0, 0])
      expect(a.state().lastColor.value).toBeNull()

      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
      rememberColor(KEY, a.state(), [10, 20, 30])
      expect(a.state().lastColor.value).toEqual([10, 20, 30])
    } finally {
      a.wrapper.unmount()
    }
  })

  it('shares the action order between users and keeps actions unique across channel sets', () => {
    const a = mountUser(() => KEY)
    const b = mountUser(() => KEY)
    const other = mountUser(() => OTHER)
    try {
      expect(a.state().currentAction).toBe(0)
      const first = startAction(a.state())
      const second = startAction(b.state())
      expect(second).toBeGreaterThan(first)
      expect(a.state().currentAction).toBe(second)
      // Another set gets a new number, never one of this set.
      expect(startAction(other.state())).toBeGreaterThan(second)
      expect(a.state().currentAction).toBe(second)
    } finally {
      a.wrapper.unmount()
      b.wrapper.unmount()
      other.wrapper.unmount()
    }
  })
})
