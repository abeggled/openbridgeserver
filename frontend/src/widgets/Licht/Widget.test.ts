// @vitest-environment jsdom
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { datapoints } from '@/api/client'
import { useDatapointsStore } from '@/stores/datapoints'
import type { DataPointValue } from '@/types'
import LichtWidget from './Widget.vue'
import { useChannelSet, type ChannelSet } from './channelSet'

vi.mock('@/api/client', () => ({
  datapoints: {
    write: vi.fn().mockResolvedValue(undefined),
  },
}))

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

const writeMock = vi.mocked(datapoints.write)
let wrapper: VueWrapper | null = null

const RGB = { dp_r: 'r', dp_g: 'g', dp_b: 'b' }
const RGBW = { ...RGB, dp_w: 'w' }
const KEY_RGB = 'obs.licht.lastColor:r|g|b'
const KEY_RGBW = 'obs.licht.lastColor:r|g|b|w'

function setValue(id: string, v: unknown): void {
  const value: DataPointValue = { id, v, u: null, t: '2026-11-29T08:00:00Z', q: 'good' }
  useDatapointsStore().values[id] = value
}

function mountWidget(config: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  wrapper = mount(LichtWidget, {
    props: { config, datapointId: null, value: null, statusValue: null, editorMode: false, ...extra },
  })
  return wrapper
}

/** Joins the shared state of a channel set, like another widget on the same channels. */
function probeChannelSet(key: string, size = 3) {
  let state!: () => ChannelSet
  const probe = mount(defineComponent({
    setup() {
      state = useChannelSet(() => key, () => size)
      return () => h('div')
    },
  }))
  return { probe, state: () => state() }
}

function toggle(w: VueWrapper) {
  return w.find('button')
}

function writes(): Array<[string, unknown]> {
  return writeMock.mock.calls.map(([id, value]) => [id as string, value])
}

beforeEach(() => {
  setActivePinia(createPinia())
  writeMock.mockClear()
  localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue(
    { left: 0, top: 0, width: 120, height: 120, right: 120, bottom: 120, x: 0, y: 0, toJSON: () => ({}) } as DOMRect,
  )
  HTMLElement.prototype.setPointerCapture = vi.fn()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Licht widget — switching object (default)', () => {
  it('writes the white level directly in switching-object mode', async () => {
    const w = mountWidget({ mode: 'rgbw', dp_switch: 'sw', ...RGBW })
    await w.get('input.slider-white').setValue('120')
    await flushPromises()

    expect(writes()).toEqual([['w', 120]])
    expect(w.text()).toContain('widgets.licht.stateOff')
  })

  it('writes the switching object and shows the translated state', async () => {
    const w = mountWidget({ mode: 'rgb', dp_switch: 'sw', ...RGB })
    expect(w.text()).toContain('widgets.licht.stateOff')

    await toggle(w).trigger('click')
    await flushPromises()

    expect(writes()).toEqual([['sw', true]])
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it('follows the switch status and ignores the colour channels', async () => {
    setValue('r', 200)
    const w = mountWidget({ mode: 'rgb', dp_switch: 'sw', dp_switch_status: 'sws', ...RGB })
    expect(w.text()).toContain('widgets.licht.stateOff')
    setValue('sws', true)
    await nextTick()
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it('disables the toggle without a switching object', () => {
    const w = mountWidget({ mode: 'rgb', ...RGB })
    expect(toggle(w).attributes('disabled')).toBeDefined()
  })

  it('labels the white slider through i18n', () => {
    const w = mountWidget({ mode: 'rgbw', ...RGBW })
    expect(w.text()).toContain('widgets.licht.whiteShort')
  })
})

describe('Licht widget — on/off layout and guards', () => {
  it('toggles an on/off light and shows the translated state', async () => {
    const w = mountWidget({ mode: 'on_off', dp_switch: 'sw' })
    expect(w.text()).toContain('widgets.licht.stateOff')
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['sw', true]])
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it.each([
    ['on_off', { editorMode: true }],
    ['on_off', { readonly: true }],
    ['rgb', { editorMode: true }],
    ['rgb', { readonly: true }],
  ])('does not switch a %s light in %o', async (mode, extra) => {
    const w = mountWidget({ mode, color_switch_mode: 'channels', dp_switch: 'sw', ...RGB }, extra)
    expect(toggle(w).attributes('disabled')).toBeDefined()
    // bypass the disabled attribute to reach the handler guard
    toggle(w).element.dispatchEvent(new MouseEvent('click'))
    await flushPromises()
    expect(writes()).toEqual([])
  })
})

describe('Licht widget — colour channel switching (#1373)', () => {
  it('derives the state from the colour channels', async () => {
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    // nothing known yet → off
    expect(w.text()).toContain('widgets.licht.stateOff')
    expect(toggle(w).attributes('disabled')).toBeUndefined()

    setValue('r', 0); setValue('g', 0); setValue('b', 0)
    await nextTick()
    expect(w.text()).toContain('widgets.licht.stateOff')

    setValue('g', 40)
    await nextTick()
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it('switches off by writing 0 to every channel one after another, then the optional switch', async () => {
    setValue('r', 255); setValue('g', 120); setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', dp_switch: 'sw', ...RGB })

    await toggle(w).trigger('click')
    await flushPromises()

    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0], ['sw', false]])
    expect(JSON.parse(localStorage.getItem(KEY_RGB)!)).toEqual([255, 120, 0])
    expect(w.text()).toContain('widgets.licht.stateOff')
  })

  it('switches back on with the last colour', async () => {
    setValue('r', 255); setValue('g', 120); setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    await toggle(w).trigger('click')
    await flushPromises()
    setValue('r', 0); setValue('g', 0); setValue('b', 0)
    await nextTick()
    writeMock.mockClear()

    await toggle(w).trigger('click')
    await flushPromises()

    // no switching object configured → only the channels
    expect(writes()).toEqual([['r', 255], ['g', 120], ['b', 0]])
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it('restores the remembered colour after a reload', async () => {
    localStorage.setItem(KEY_RGBW, JSON.stringify([10, 20, 30, 40]))
    setValue('r', 0); setValue('g', 0); setValue('b', 0); setValue('w', 0)
    const w = mountWidget({ mode: 'rgbw', color_switch_mode: 'channels', ...RGBW })

    await toggle(w).trigger('click')
    await flushPromises()

    expect(writes()).toEqual([['r', 10], ['g', 20], ['b', 30], ['w', 40]])
  })

  it('falls back to the wheel colour without a remembered one', async () => {
    const w = mountWidget({ mode: 'rgbw', color_switch_mode: 'channels', ...RGBW })

    await toggle(w).trigger('click')
    await flushPromises()

    // default wheel position: hue 30, saturation 80 → white channel stays 0
    expect(writes()).toEqual([['r', 255], ['g', 153], ['b', 51], ['w', 0]])
  })

  it('leaves out an unconfigured white channel', async () => {
    setValue('r', 0); setValue('g', 0); setValue('b', 9)
    const w = mountWidget({ mode: 'rgbw', color_switch_mode: 'channels', ...RGB })

    await toggle(w).trigger('click')
    await flushPromises()

    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0]])
    expect(JSON.parse(localStorage.getItem(KEY_RGB)!)).toEqual([0, 0, 9])
  })

  it('treats a channel without a value as 0 when switching off', async () => {
    setValue('r', 100)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    expect(w.text()).toContain('widgets.licht.stateOn')

    await toggle(w).trigger('click')
    await flushPromises()

    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0]])
    expect(JSON.parse(localStorage.getItem(KEY_RGB)!)).toEqual([100, 0, 0])
  })

  it('disables the toggle until R, G and B are configured', () => {
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', dp_r: 'r', dp_g: 'g', dp_switch: 'sw' })
    expect(toggle(w).attributes('disabled')).toBeDefined()
  })

  it('remembers a colour as soon as every channel reports one', async () => {
    mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    setValue('r', 5)
    await nextTick()
    expect(localStorage.getItem(KEY_RGB)).toBeNull()

    setValue('g', 6); setValue('b', 7)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB)!)).toEqual([5, 6, 7])

    // black is never remembered
    setValue('r', 0); setValue('g', 0); setValue('b', 0)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB)!)).toEqual([5, 6, 7])
  })

  it('does not remember colours in switching-object mode', async () => {
    mountWidget({ mode: 'rgb', ...RGB })
    setValue('r', 5); setValue('g', 6); setValue('b', 7)
    await nextTick()
    expect(localStorage.getItem(KEY_RGB)).toBeNull()
  })

  it('ignores corrupt or mismatching remembered colours', async () => {
    localStorage.setItem(KEY_RGB, '{not json')
    const corrupt = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    await toggle(corrupt).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 153], ['b', 51]])
    corrupt.unmount()
    writeMock.mockClear()

    for (const stored of [[1, 2], [1, 'x', 3], { r: 1 }]) {
      localStorage.setItem(KEY_RGB, JSON.stringify(stored))
      const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
      await toggle(w).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 255], ['g', 153], ['b', 51]])
      w.unmount()
      writeMock.mockClear()
    }
    wrapper = null
  })

  it('keeps working when storage is unavailable', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
    setValue('r', 1); setValue('g', 2); setValue('b', 3)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    await toggle(w).trigger('click')
    await flushPromises()
    setValue('r', 0); setValue('g', 0); setValue('b', 0)
    await nextTick()
    writeMock.mockClear()

    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 1], ['g', 2], ['b', 3]])
  })

  it('reloads the remembered colour when the channels change', async () => {
    localStorage.setItem('obs.licht.lastColor:r2|g|b', JSON.stringify([7, 8, 9]))
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    await w.setProps({ config: { mode: 'rgb', color_switch_mode: 'channels', ...RGB, dp_r: 'r2' } })

    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r2', 7], ['g', 8], ['b', 9]])
  })

  it('shows a channel-switched light as on after a colour pick', async () => {
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const canvas = w.find('canvas')
    await canvas.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await canvas.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()

    expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it('leaves the state to the switch status after a colour pick in switching-object mode', async () => {
    const w = mountWidget({ mode: 'rgb', dp_switch: 'sw', ...RGB })
    const canvas = w.find('canvas')
    await canvas.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await canvas.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()

    expect(w.text()).toContain('widgets.licht.stateOff')
  })

  it('keeps the wheel position when the light reports black', async () => {
    setValue('r', 0); setValue('g', 0); setValue('b', 255)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    setValue('b', 0)
    await nextTick()
    await toggle(w).trigger('click')
    await flushPromises()

    // the wheel still holds blue (hue 240, saturation 100), not the black → white jump
    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 255]])
  })
})

describe('Licht widget — channel switching sequences (#1373 review)', () => {
  /** Holds every write of `id` with `value` until the returned release function is called. */
  function holdWrite(id: string, value: unknown) {
    let release!: () => void
    const gate = new Promise<void>(resolve => { release = resolve })
    const applied = new Map<string, unknown>()
    writeMock.mockImplementation(async (wid, wvalue) => {
      if (wid === id && wvalue === value) await gate
      applied.set(wid as string, wvalue)
    })
    return { release, applied }
  }

  afterEach(() => {
    writeMock.mockReset()
    writeMock.mockResolvedValue(undefined)
  })

  it('restores the pre-off colour when channel feedback arrives separately', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })

    await toggle(w).trigger('click')
    await flushPromises()
    setValue('r', 0)
    await nextTick()
    setValue('g', 0)
    await nextTick()
    writeMock.mockClear()

    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 90], ['g', 40], ['b', 0]])
  })

  it('remembers colour changes again once the light is fully off', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })

    await toggle(w).trigger('click')
    await flushPromises()
    setValue('r', 0)
    setValue('g', 0)
    await nextTick()
    // switched on elsewhere with a new colour
    setValue('b', 70)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([0, 0, 70])
  })

  it('keeps the latest switch intent when the previous write is slow', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const { release, applied } = holdWrite('r', 0)

    await toggle(w).trigger('click')
    expect(writes()).toEqual([['r', 0]])
    await toggle(w).trigger('click')
    await flushPromises()
    release()
    await flushPromises()

    expect(writes()).toEqual([['r', 0], ['r', 90], ['g', 40], ['b', 20]])
    expect(['r', 'g', 'b'].map(id => applied.get(id))).toEqual([90, 40, 20])
  })

  it('skips a queued sequence that a newer click superseded before it started', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const { release, applied } = holdWrite('r', 0)

    await toggle(w).trigger('click')   // off, held
    await toggle(w).trigger('click')   // on, queued
    await toggle(w).trigger('click')   // off again, supersedes the queued on
    release()
    await flushPromises()

    expect(writes()).toEqual([['r', 0], ['r', 0], ['g', 0], ['b', 0]])
    expect(['r', 'g', 'b'].map(id => applied.get(id))).toEqual([0, 0, 0])
  })

  it('keeps showing on when an off command leaves one channel on', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })

    writeMock.mockRejectedValueOnce(new Error('rejected'))
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0]])

    setValue('g', 0)
    await nextTick()
    setValue('b', 0)
    await nextTick()
    expect(w.text()).toContain('widgets.licht.stateOn')

    // the retry switches off and the next on still restores the colour from before the first attempt
    writeMock.mockClear()
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0]])
    setValue('r', 0)
    await nextTick()
    writeMock.mockClear()
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 90], ['g', 40], ['b', 20]])
  })

  it('leaves a newer click its optimistic state when a superseded sequence had a failed write', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', dp_switch: 'sw', ...RGB })
    let release!: () => void
    const gate = new Promise<void>(resolve => { release = resolve })
    writeMock.mockImplementation(async (id, value) => {
      if (id === 'r' && value === 0) throw new Error('rejected')
      if (id === 'sw' && value === false) await gate
    })

    await toggle(w).trigger('click')   // off: red fails, switching object held
    await flushPromises()
    await toggle(w).trigger('click')   // on: supersedes while the switching object write is in flight
    release()
    await flushPromises()

    expect(writes().slice(-4)).toEqual([['r', 90], ['g', 40], ['b', 20], ['sw', true]])
    expect(w.text()).toContain('widgets.licht.stateOn')
  })

  it('clears a pending off when a colour is picked', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    writeMock.mockRejectedValueOnce(new Error('rejected'))
    await toggle(w).trigger('click')
    await flushPromises()

    const canvas = w.find('canvas')
    await canvas.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await canvas.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    setValue('r', 255)
    setValue('g', 0)
    setValue('b', 0)
    await nextTick()

    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([255, 0, 0])
  })

  it('keeps the pre-off colour when two widgets share channels', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 0)
    const config = { mode: 'rgb', color_switch_mode: 'channels', ...RGB }
    const sender = mountWidget(config)
    const observer = mountWidget(config)
    try {
      await toggle(sender).trigger('click')
      await flushPromises()
      setValue('r', 0)
      await nextTick()
      setValue('g', 0)
      await nextTick()
    } finally {
      sender.unmount()
      observer.unmount()
    }

    writeMock.mockClear()
    const reopened = mountWidget(config)
    await toggle(reopened).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 90], ['g', 40], ['b', 0]])
  })

  it('keeps the colour when the light is switched off elsewhere, one channel at a time', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    setValue('b', 30)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([90, 40, 30])

    setValue('r', 0)
    await nextTick()
    setValue('b', 0)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([90, 40, 30])

    // a channel rising again is a colour of its own
    setValue('r', 10)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([10, 40, 0])
  })

  it('keeps a newer colour choice when an off write is still pending', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })

    let releaseRed!: () => void
    const pendingRed = new Promise<void>(resolve => { releaseRed = resolve })
    const applied = new Map<string, unknown>()
    writeMock.mockImplementation(async (id, value) => {
      if (id === 'r' && value === 0) await pendingRed
      applied.set(id, value)
    })
    try {
      await toggle(w).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 0]])

      const wheel = w.find('canvas')
      await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
      await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
      await flushPromises()

      releaseRed()
      await flushPromises()
      expect(['r', 'g', 'b'].map(id => applied.get(id))).toEqual([255, 0, 0])
    } finally {
      releaseRed()
      await flushPromises()
    }
  })

  it('stops a colour pick that a newer action superseded', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const { release, applied } = holdWrite('r', 255)

    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })   // red held
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })   // queued, supersedes
    await toggle(w).trigger('click')                                                // off, supersedes both
    release()
    await flushPromises()

    expect(writes()).toEqual([['r', 255], ['r', 0], ['g', 0], ['b', 0]])
    expect(['r', 'g', 'b'].map(id => applied.get(id))).toEqual([0, 0, 0])
  })
  it('restores the last picked colour when the wheel only zeroes a channel', async () => {
    setValue('r', 250)
    setValue('g', 40)
    setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    setValue('r', 255)
    await nextTick()
    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
    setValue('g', 0)
    await nextTick()

    // The wall switch subsequently turns the light off.
    setValue('r', 0)
    await nextTick()
    writeMock.mockClear()
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
  })

  it('does not remember a colour pick whose write was rejected', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    writeMock.mockRejectedValueOnce(new Error('rejected'))
    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    expect(localStorage.getItem(KEY_RGB)).toBeNull()
  })

  it('remembers a picked colour with the white level it does not touch, or 0 without one', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgbw', color_switch_mode: 'channels', ...RGBW })
    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    expect(JSON.parse(localStorage.getItem(KEY_RGBW) ?? 'null')).toEqual([255, 0, 0, 0])

    setValue('w', 30)
    await nextTick()
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    expect(JSON.parse(localStorage.getItem(KEY_RGBW) ?? 'null')).toEqual([255, 0, 0, 30])
  })

  it('keeps a newer white level when an off write is pending', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 0)
    setValue('w', 20)
    const w = mountWidget({ mode: 'rgbw', color_switch_mode: 'channels', ...RGBW })
    let release!: () => void
    const pending = new Promise<void>(resolve => { release = resolve })
    let appliedWhite: unknown
    writeMock.mockImplementation(async (id, value) => {
      if (id !== 'w') return
      if (value === 0) await pending
      appliedWhite = value
    })
    try {
      await toggle(w).trigger('click')
      await flushPromises()
      expect(writes()).toContainEqual(['w', 0])
      await w.get('input.slider-white').setValue('180')
      await flushPromises()
      release()
      await flushPromises()
      expect(appliedWhite).toBe(180)
      expect(w.text()).toContain('widgets.licht.stateOn')
    } finally {
      release()
      await flushPromises()
    }
  })

  it('writes a white level of 0 through the queue without claiming the light is on', async () => {
    setValue('r', 0)
    setValue('g', 0)
    setValue('b', 0)
    setValue('w', 20)
    const w = mountWidget({ mode: 'rgbw', color_switch_mode: 'channels', ...RGBW })
    setValue('w', 0)
    await nextTick()
    await w.get('input.slider-white').setValue('0')
    await flushPromises()
    expect(writes()).toEqual([['w', 0]])
    expect(w.text()).toContain('widgets.licht.stateOff')
  })

  it('keeps the confirmed colour when the widget switches off before all feedback', async () => {
    setValue('r', 100)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })

    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([255, 0, 0])

    setValue('r', 255)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([255, 0, 0])

    writeMock.mockClear()
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0]])

    for (const channel of ['r', 'g', 'b']) {
      setValue(channel, 0)
      await nextTick()
    }

    writeMock.mockClear()
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
  })

  it('keeps the latest colour when another widget finishes an older pick late', async () => {
    const config = { mode: 'rgb', color_switch_mode: 'channels', ...RGB }
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const older = mountWidget(config)
    const newer = mountWidget(config)

    let release!: () => void
    const pending = new Promise<void>(resolve => { release = resolve })
    let delayFirstBlueWrite = true
    writeMock.mockImplementation(async (id, value) => {
      if (id === 'b' && value === 0 && delayFirstBlueWrite) {
        delayFirstBlueWrite = false
        await pending
      }
    })

    try {
      const red = { clientX: 120, clientY: 60, pointerId: 1 }
      await older.get('canvas').trigger('pointerdown', red)
      await older.get('canvas').trigger('pointerup', red)
      await flushPromises()
      expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])

      writeMock.mockClear()
      const green = { clientX: 30, clientY: 112, pointerId: 1 }
      await newer.get('canvas').trigger('pointerdown', green)
      await newer.get('canvas').trigger('pointerup', green)
      await flushPromises()
      expect(writes()).toEqual([['r', 0], ['g', 255], ['b', 0]])
      setValue('r', 0)
      setValue('g', 255)
      setValue('b', 0)
      await nextTick()

      release()
      await flushPromises()

      setValue('g', 0) // Wall switch
      await nextTick()
      writeMock.mockClear()
      await toggle(newer).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 0], ['g', 255], ['b', 0]])
    } finally {
      release()
      await flushPromises()
      older.unmount()
      writeMock.mockResolvedValue(undefined)
    }
  })

  it('restores the selected colour from another widget after staggered feedback', async () => {
    const config = { mode: 'rgb', color_switch_mode: 'channels', ...RGB }
    setValue('r', 100)
    setValue('g', 40)
    setValue('b', 20)
    const picker = mountWidget(config)
    const observer = mountWidget(config)
    try {
      const wheel = picker.find('canvas')
      await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
      await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
      await flushPromises()
      expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])

      for (const [id, value] of [['r', 255], ['g', 0], ['b', 0]] as const) {
        setValue(id, value)
        await nextTick()
      }

      // The wall switch turns the lamp off after the selected colour was reached.
      setValue('r', 0)
      await nextTick()

      writeMock.mockClear()
      await toggle(observer).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
    } finally {
      picker.unmount()
    }
  })

  it('keeps a confirmed colour when feedback reports channels separately', async () => {
    setValue('r', 100)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })

    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([255, 0, 0])

    setValue('r', 255)
    await nextTick()
    setValue('g', 0)
    await nextTick()
    setValue('b', 0)
    await nextTick()

    // Switching off elsewhere must not change the last selected colour.
    setValue('r', 0)
    await nextTick()
    writeMock.mockClear()
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
  })

  it('keeps the remembered colour while switch-on feedback arrives channel by channel', async () => {
    localStorage.setItem(KEY_RGB, JSON.stringify([255, 40, 20]))
    setValue('r', 0)
    setValue('g', 0)
    setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    await toggle(w).trigger('click')
    await flushPromises()
    expect(writes()).toEqual([['r', 255], ['g', 40], ['b', 20]])

    // Only red has reported when the wall switch turns the light off again.
    setValue('r', 255)
    await nextTick()
    setValue('r', 0)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([255, 40, 20])
  })

  it('remembers a colour set elsewhere while a pick is being acknowledged', async () => {
    setValue('r', 100)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const wheel = w.find('canvas')
    await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
    await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
    await flushPromises()

    // Green reports a value the pick did not write: someone else changed the colour.
    setValue('g', 70)
    await nextTick()
    expect(JSON.parse(localStorage.getItem(KEY_RGB) ?? 'null')).toEqual([100, 70, 20])
  })

  it('clears its pending switch-on colour for every widget when a channel write is rejected', async () => {
    localStorage.setItem(KEY_RGB, JSON.stringify([255, 0, 0]))
    setValue('r', 0)
    setValue('g', 0)
    setValue('b', 0)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const { probe, state } = probeChannelSet(KEY_RGB)
    try {
      writeMock.mockRejectedValueOnce(new Error('rejected'))
      await toggle(w).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 255], ['g', 0], ['b', 0]])
      expect(state().pendingTarget).toBeNull()
    } finally {
      probe.unmount()
    }
  })

  it('leaves the pending colour of another widget alone when its own pick is rejected', async () => {
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const w = mountWidget({ mode: 'rgb', color_switch_mode: 'channels', ...RGB })
    const { probe, state } = probeChannelSet(KEY_RGB)
    try {
      // While this pick writes, another widget on the same channels starts its own colour.
      writeMock.mockImplementationOnce(async () => {
        state().pendingTarget = [0, 0, 255]
        throw new Error('rejected')
      })
      const wheel = w.find('canvas')
      await wheel.trigger('pointerdown', { clientX: 120, clientY: 60, pointerId: 1 })
      await wheel.trigger('pointerup', { clientX: 120, clientY: 60, pointerId: 1 })
      await flushPromises()
      expect(state().pendingTarget).toEqual([0, 0, 255])
      expect(localStorage.getItem(KEY_RGB)).toBeNull()
    } finally {
      probe.unmount()
    }
  })

  it('clears the old widget’s Off intent when a second widget keeps the light on', async () => {
    const config = { mode: 'rgb', color_switch_mode: 'channels', ...RGB }
    setValue('r', 90)
    setValue('g', 40)
    setValue('b', 20)
    const older = mountWidget(config)
    const newer = mountWidget(config)

    let release!: () => void
    const pending = new Promise<void>(resolve => { release = resolve })
    writeMock.mockImplementationOnce(async () => { await pending })

    try {
      await toggle(older).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 0]])

      // Acknowledge the first Off write. Green and blue are still lit.
      setValue('r', 0)
      await nextTick()

      const green = { clientX: 30, clientY: 112, pointerId: 1 }
      await newer.get('canvas').trigger('pointerdown', green)
      await newer.get('canvas').trigger('pointerup', green)
      await flushPromises()
      expect(writes().slice(1)).toEqual([['r', 0], ['g', 255], ['b', 0]])
      setValue('g', 255)
      setValue('b', 0)
      await nextTick()

      release()
      await flushPromises()
      expect(newer.text()).toContain('widgets.licht.stateOn')
      expect(older.text()).toContain('widgets.licht.stateOn')

      writeMock.mockClear()
      await toggle(older).trigger('click')
      await flushPromises()
      expect(writes()).toEqual([['r', 0], ['g', 0], ['b', 0]])
    } finally {
      release()
      await flushPromises()
      older.unmount()
      newer.unmount()
    }
  })
})
