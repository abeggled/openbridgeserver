// @vitest-environment jsdom
/**
 * Issue #1565 — each Energiefluss node can show an optional second object
 * (e.g. a battery's SoC) in its own value line. The first line and its role
 * for flow direction and animation stay unchanged.
 */
import { mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import type { DataPointValue } from '@/types'
import { useFormatStore } from '@/stores/format'
import { WidgetRegistry } from '@/widgets/registry'
import de from '@/locales/de.json'
import en from '@/locales/en.json'
import EnergieflussWidget from './Widget.vue'
import EnergieflussConfig from './Config.vue'
import './index'

// Reactive like the real store, so a value change re-renders the widget.
const storeValues = reactive(new Map<string, DataPointValue>())

vi.mock('@/stores/datapoints', () => ({
  useDatapointsStore: () => ({
    getValue: (id: string) => storeValues.get(id) ?? null,
    subscribe: vi.fn(),
  }),
}))

vi.mock('@/composables/useIcons', () => ({
  useIcons: () => ({
    getSvg: vi.fn().mockResolvedValue(''),
    isSvgIcon: vi.fn().mockReturnValue(false),
    svgIconName: vi.fn(),
  }),
}))

function makeI18n(locale: 'de' | 'en' = 'de') {
  return createI18n({ legacy: false, locale, fallbackLocale: 'en', messages: { de, en } })
}

function dpValue(value: unknown, unit: string | null = null): DataPointValue {
  return { id: 'dp', v: value, u: unit, t: '2026-12-17T00:00:00Z', q: 'good' }
}

interface Entity {
  id: string
  direction?: string
  secondary_dp_id?: string
  secondary_label?: string
  secondary_unit?: string
  secondary_decimals?: number
}

function node(id: string, extra: Partial<Entity> = {}): Entity & Record<string, unknown> {
  return { id, label: id, icon: '⚡', color: '#22c55e', direction: 'bidirectional', unit: 'W', decimals: 1, invert: false, ...extra }
}

let wrapper: VueWrapper | null = null

function mountWidget(entities: Entity[], opts: { editorMode?: boolean; locale?: 'de' | 'en' } = {}) {
  wrapper = mount(EnergieflussWidget, {
    props: {
      config: { entities },
      datapointId: null,
      value: null,
      editorMode: opts.editorMode ?? false,
    },
    global: { plugins: [makeI18n(opts.locale)] },
  })
  return wrapper
}

function textOf(testId: string): string {
  return wrapper!.find(`[data-testid="${testId}"]`).text()
}

function yOf(w: VueWrapper, testId: string): number {
  return Number(w.find(`[data-testid="${testId}"]`).attributes('y'))
}

beforeEach(() => {
  setActivePinia(createPinia())
  storeValues.clear()
  useFormatStore().regionFormatSetting = 'de-CH'
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('Energiefluss second value line (#1565)', () => {
  it('shows power in the first and the labelled SoC in the second line', () => {
    storeValues.set('dp-bat', dpValue(-1200, 'W'))
    storeValues.set('dp-soc', dpValue(78, '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_label: 'SoC' })])

    expect(textOf('ef-value-0')).toBe('-1.2 kW')
    expect(textOf('ef-secondary-0')).toBe('SoC 78 %')
  })

  it('renders no second line and keeps the layout without a second object', () => {
    storeValues.set('dp-pv', dpValue(500, 'W'))

    const w = mountWidget([node('dp-pv')])

    expect(w.find('[data-testid="ef-secondary-0"]').exists()).toBe(false)
    expect(textOf('ef-value-0')).toBe('500.0 W')
    // Single node on top: value sits 7 units above the node circle (r=16) at y=52.
    expect(yOf(w, 'ef-value-0')).toBe(52 - 16 - 7)
  })

  it('updates the second line live when its object changes', async () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(50, '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })])
    expect(textOf('ef-secondary-0')).toBe('50 %')

    storeValues.set('dp-soc', dpValue(51, '%'))
    await nextTick()
    expect(textOf('ef-secondary-0')).toBe('51 %')
  })

  it('uses the configured unit and decimals for an object without unit', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(0.785, null))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_unit: '%', secondary_decimals: 1 })])

    expect(textOf('ef-secondary-0')).toBe('0.8 %')
  })

  it('prefers the object unit over the configured unit, like the first line', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(78, '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_unit: 'Prozent' })])

    expect(textOf('ef-secondary-0')).toBe('78 %')
  })

  it('uses the configured unit when the object reports an empty unit', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(78, ''))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_unit: '%' })])

    expect(textOf('ef-secondary-0')).toBe('78 %')
  })

  it('treats an empty object unit the same on the power and house lines', () => {
    storeValues.set('dp-pv', dpValue(500, ''))
    storeValues.set('dp-house', dpValue(300, ''))

    wrapper = mount(EnergieflussWidget, {
      props: {
        config: { house_dp: 'dp-house', house_unit: 'VA', entities: [node('dp-pv', { unit: 'VA' } as Partial<Entity>)] },
        datapointId: null,
        value: null,
        editorMode: false,
      },
      global: { plugins: [makeI18n()] },
    })

    expect(textOf('ef-value-0')).toBe('500.0 VA')
    expect(textOf('ef-house-value')).toBe('300.0 VA')
  })

  it('omits the unit when neither config nor object has one', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-cnt', dpValue(3, null))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-cnt' })])

    expect(textOf('ef-secondary-0')).toBe('3')
  })

  it('parses numeric strings like the first line', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue('42', '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })])

    expect(textOf('ef-secondary-0')).toBe('42 %')
  })

  it.each([
    ['loading', undefined, '…'],
    ['non-numeric', 'n/a', '—'],
  ])('shows the %s state with the label kept', (_state, value, expected) => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    if (value !== undefined) storeValues.set('dp-soc', dpValue(value, '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_label: 'SoC' })])

    expect(textOf('ef-secondary-0')).toBe(`SoC ${expected}`)
  })

  it('shows a placeholder in the editor', () => {
    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })], { editorMode: true })

    expect(textOf('ef-secondary-0')).toBe('—')
    expect(textOf('ef-value-0')).toBe('—')
  })

  it('shows the second line while the first value is still loading', () => {
    storeValues.set('dp-soc', dpValue(78, '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })])

    expect(textOf('ef-value-0')).toBe('…')
    expect(textOf('ef-secondary-0')).toBe('78 %')
  })

  it('leaves flow direction and animation to the primary object', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(5000, 'W'))

    const w = mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })])

    // An idle primary keeps the flow dot hidden whatever the second object says.
    expect(w.find('[data-testid="ef-dot-0"]').attributes('style')).toContain('display: none')
  })

  it('translates the labelled line for the active locale', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(78, '%'))

    mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_label: 'SoC' })], { locale: 'en' })

    expect(textOf('ef-secondary-0')).toBe('SoC 78 %')
  })

  it('translates the empty state', () => {
    const w = mountWidget([], { locale: 'en' })

    expect(w.text()).toContain('No energy nodes configured.')
    expect(w.text()).toContain('Please configure the widget.')
  })
})

describe('Energiefluss text layout with a second line (#1565)', () => {
  // Four nodes land on the four sides: 0 above, 1 right, 2 below, 3 left.
  const ids = ['dp-a', 'dp-b', 'dp-c', 'dp-d']

  function mountFour(withSecondary: boolean) {
    for (const id of ids) storeValues.set(id, dpValue(100, 'W'))
    storeValues.set('dp-soc', dpValue(50, '%'))
    return mountWidget(ids.map((id) => node(id, withSecondary ? { secondary_dp_id: 'dp-soc' } : {})))
  }

  function lineYs(w: VueWrapper, i: number) {
    const texts = w.findAll('svg g g')[i].findAll('text')
    // [icon, label, value, (secondary)]
    return texts.slice(1).map((t) => Number(t.attributes('y')))
  }

  it('keeps the existing positions without a second object', () => {
    const w = mountFour(false)
    // above (y=52), right (y=140), below (y=228), left (y=140)
    expect(lineYs(w, 0)).toEqual([52 - 32, 52 - 23])
    expect(lineYs(w, 1)).toEqual([136, 146])
    expect(lineYs(w, 2)).toEqual([228 + 24, 228 + 33])
    expect(lineYs(w, 3)).toEqual([136, 146])
  })

  it('stacks label, value and second line without overlapping the node', () => {
    const w = mountFour(true)

    // above: label on top, then the second line, the power value stays next to the circle
    expect(lineYs(w, 0)).toEqual([52 - 41, 52 - 23, 52 - 32])
    // right/left: the block stays centred on the node
    expect(lineYs(w, 1)).toEqual([131.5, 141.5, 150.5])
    expect(lineYs(w, 3)).toEqual([131.5, 141.5, 150.5])
    // below: label and value keep their place, the second line is the outermost (lowest)
    expect(lineYs(w, 2)).toEqual([228 + 24, 228 + 33, 228 + 42])

    // every line stays within the 280×280 view box
    for (let i = 0; i < 4; i++) {
      for (const y of lineYs(w, i)) {
        expect(y).toBeGreaterThan(8)
        expect(y).toBeLessThan(280)
      }
    }

    const anchors = [0, 1, 2, 3].map((i) =>
      w.find(`[data-testid="ef-secondary-${i}"]`).attributes('text-anchor'),
    )
    expect(anchors).toEqual(['middle', 'start', 'middle', 'end'])
  })
})

describe('Energiefluss view box fits the labels (#1565)', () => {
  const proto = SVGElement.prototype as unknown as { getBBox?: () => DOMRect }
  let bbox: () => DOMRect

  function box(x: number, y: number, width: number, height: number): DOMRect {
    return { x, y, width, height } as DOMRect
  }

  beforeEach(() => {
    proto.getBBox = () => bbox()
  })

  afterEach(() => {
    delete proto.getBBox
  })

  function viewBoxOf(w: VueWrapper) {
    return w.find('svg').attributes('viewBox')
  }

  it('keeps the 280 frame when everything fits', async () => {
    bbox = () => box(20, 5, 240, 270)
    storeValues.set('dp-bat', dpValue(0, 'W'))

    const w = mountWidget([node('dp-bat')])
    await nextTick()

    expect(viewBoxOf(w)).toBe('0 0 280 280')
  })

  it('widens the frame symmetrically when a side label runs past the edge', async () => {
    // "SoC 78 %" on a right node ends at x=282.41 in Chromium.
    bbox = () => box(20, 5, 262.41, 270)
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(78, '%'))

    const w = mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })])
    await nextTick()

    const [x, y, width, height] = viewBoxOf(w)!.split(' ').map(Number)
    expect(x).toBeCloseTo(-4.41)
    expect(width).toBeCloseTo(288.82)
    expect([y, height]).toEqual([0, 280])
  })

  it('grows the frame vertically for text above the top edge', async () => {
    bbox = () => box(20, -3, 240, 270)
    storeValues.set('dp-bat', dpValue(0, 'W'))

    const w = mountWidget([node('dp-bat')])
    await nextTick()

    expect(viewBoxOf(w)).toBe('0 -5 280 290')
  })

  it('refits when a value changes the text width', async () => {
    let right = 270
    bbox = () => box(20, 5, right - 20, 270)
    storeValues.set('dp-bat', dpValue(0, 'W'))
    storeValues.set('dp-soc', dpValue(5, '%'))

    const w = mountWidget([node('dp-bat', { secondary_dp_id: 'dp-soc' })])
    await nextTick()
    expect(viewBoxOf(w)).toBe('0 0 280 280')

    right = 290
    storeValues.set('dp-soc', dpValue(100, '%'))
    await nextTick()
    await nextTick()
    expect(viewBoxOf(w)).toBe('-12 0 304 280')
  })

  it('renders text at geometric precision so its width does not follow the scale', () => {
    storeValues.set('dp-bat', dpValue(0, 'W'))
    bbox = () => box(20, 5, 240, 270)

    const w = mountWidget([node('dp-bat')])

    expect(w.find('svg').attributes('text-rendering')).toBe('geometricPrecision')
  })

  it.each([
    ['a hidden widget measures 0x0', () => box(0, 0, 0, 0)],
    ['the browser cannot measure an unrendered svg', () => { throw new Error('NS_ERROR_FAILURE') }],
  ])('keeps the frame when %s', async (_case, measure) => {
    bbox = measure
    storeValues.set('dp-bat', dpValue(0, 'W'))

    const w = mountWidget([node('dp-bat')])
    await nextTick()

    expect(viewBoxOf(w)).toBe('0 0 280 280')
  })
})

describe('Energiefluss refits after a late font swap (#1565)', () => {
  const proto = SVGElement.prototype as unknown as { getBBox?: () => DOMRect }
  let right: number
  let observers: { cb: () => void; observed: Element[]; disconnected: boolean }[]

  class FakeResizeObserver {
    entry: { cb: () => void; observed: Element[]; disconnected: boolean }
    constructor(cb: () => void) {
      this.entry = { cb, observed: [], disconnected: false }
      observers.push(this.entry)
    }
    observe(el: Element) { this.entry.observed.push(el) }
    disconnect() { this.entry.disconnected = true }
  }

  function viewBoxOf(w: VueWrapper) {
    return w.find('svg').attributes('viewBox')
  }

  beforeEach(() => {
    right = 270
    observers = []
    proto.getBBox = () => ({ x: 20, y: 5, width: right - 20, height: 270 }) as DOMRect
  })

  afterEach(() => {
    delete proto.getBBox
    vi.unstubAllGlobals()
    delete (document as { fonts?: unknown }).fonts
  })

  it('refits when the content grows without a value change', async () => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
    storeValues.set('dp-bat', dpValue(0, 'W'))

    const w = mountWidget([node('dp-bat')])
    await nextTick()
    expect(viewBoxOf(w)).toBe('0 0 280 280')
    expect(observers).toHaveLength(1)
    expect(observers[0].observed[0].tagName).toBe('g')

    right = 290 // Inter ersetzt die Ersatzschrift, der Text wird breiter
    observers[0].cb()
    await nextTick()
    expect(viewBoxOf(w)).toBe('-12 0 304 280')

    w.unmount()
    wrapper = null
    expect(observers[0].disconnected).toBe(true)
  })

  it('drops the observer when the svg goes away', async () => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
    storeValues.set('dp-bat', dpValue(0, 'W'))

    const w = mountWidget([node('dp-bat')])
    await nextTick()
    await w.setProps({ config: { entities: [] } })
    await nextTick()

    expect(w.find('svg').exists()).toBe(false)
    expect(observers[0].disconnected).toBe(true)
  })

  it('refits once a font has loaded and stops listening when unmounted', async () => {
    const listeners = new Set<() => void>()
    let fontsReady!: () => void
    Object.defineProperty(document, 'fonts', {
      configurable: true,
      value: {
        ready: new Promise<void>((resolve) => { fontsReady = resolve }),
        addEventListener: (_type: string, cb: () => void) => listeners.add(cb),
        removeEventListener: (_type: string, cb: () => void) => listeners.delete(cb),
      },
    })
    storeValues.set('dp-bat', dpValue(0, 'W'))

    const w = mountWidget([node('dp-bat')])
    await nextTick()
    expect(viewBoxOf(w)).toBe('0 0 280 280')
    expect(listeners.size).toBe(1)

    right = 290
    fontsReady()
    await new Promise((r) => setTimeout(r))
    await nextTick()
    expect(viewBoxOf(w)).toBe('-12 0 304 280')

    right = 300
    for (const cb of listeners) cb()
    await nextTick()
    expect(viewBoxOf(w)).toBe('-22 0 324 280')

    w.unmount()
    wrapper = null
    expect(listeners.size).toBe(0)
  })
})

describe('Energiefluss datapoint subscription (#1565)', () => {
  it('subscribes the second objects next to the primary and house objects', () => {
    const def = WidgetRegistry.get('Energiefluss')!
    const ids = def.getExtraDatapointIds!({
      house_dp: 'dp-house',
      entities: [
        { id: 'dp-bat', secondary_dp_id: 'dp-soc' },
        { id: 'dp-pv' },
        { id: 'dp-grid', secondary_dp_id: '' },
      ],
    })

    expect(ids).toEqual(['dp-bat', 'dp-soc', 'dp-pv', 'dp-grid', 'dp-house'])
  })

  it('copes with a config without entities', () => {
    const def = WidgetRegistry.get('Energiefluss')!
    expect(def.getExtraDatapointIds!({})).toEqual([])
  })
})

describe('Energiefluss config: second object (#1565)', () => {
  function mountConfig(entities: Array<Record<string, unknown>>) {
    return mount(EnergieflussConfig, {
      props: { modelValue: { label: '', entities } },
      global: {
        plugins: [makeI18n()],
        stubs: { DataPointPicker: true, IconPicker: true },
      },
    })
  }

  function lastEntities(w: VueWrapper): Array<Record<string, unknown>> {
    const events = w.emitted('update:modelValue')!
    return (events[events.length - 1][0] as { entities: Array<Record<string, unknown>> }).entities
  }

  function pickers(w: VueWrapper, i: number) {
    return w.find(`[data-testid="ef-cfg-secondary-${i}"]`).findAllComponents({ name: 'DataPointPicker' })
  }

  it('offers a second object picker but no detail fields until one is chosen', () => {
    const w = mountConfig([node('dp-bat')])

    expect(w.find('[data-testid="ef-cfg-secondary-0"]').text()).toContain('Zweite Wertzeile')
    expect(pickers(w, 0)).toHaveLength(1)
    expect(w.find('[data-testid="ef-cfg-secondary-label-0"]').exists()).toBe(false)
    // only configured nodes get the section
    expect(w.find('[data-testid="ef-cfg-secondary-1"]').exists()).toBe(false)
  })

  it('stores a chosen second object with label, unit and decimals', async () => {
    const w = mountConfig([node('dp-bat')])

    await pickers(w, 0)[0].vm.$emit('update:modelValue', 'dp-soc')
    await w.find('[data-testid="ef-cfg-secondary-label-0"]').setValue('SoC')
    await w.find('[data-testid="ef-cfg-secondary-unit-0"]').setValue('%')
    await w.find('[data-testid="ef-cfg-secondary-decimals-0"]').setValue('1')

    expect(lastEntities(w)[0]).toMatchObject({
      id: 'dp-bat',
      secondary_dp_id: 'dp-soc',
      secondary_label: 'SoC',
      secondary_unit: '%',
      secondary_decimals: 1,
    })
    expect(w.find('[data-testid="ef-cfg-secondary-label-0"]').attributes('placeholder')).toBe('Bezeichnung (z.B. SoC)')
  })

  it('loads an existing second object and drops its fields once it is cleared', async () => {
    const w = mountConfig([node('dp-bat', { secondary_dp_id: 'dp-soc', secondary_label: 'SoC', secondary_unit: '%', secondary_decimals: 0 })])

    expect((w.find('[data-testid="ef-cfg-secondary-label-0"]').element as HTMLInputElement).value).toBe('SoC')

    await pickers(w, 0)[0].vm.$emit('update:modelValue', null)

    const saved = lastEntities(w)[0]
    expect(saved.id).toBe('dp-bat')
    expect(Object.keys(saved).filter((k) => k.startsWith('secondary_'))).toEqual([])
  })

  it('keeps existing nodes free of second-object fields when saved', async () => {
    const w = mountConfig([node('dp-pv')])

    await w.find('input[type="checkbox"]').setValue(true)

    const saved = lastEntities(w)[0]
    expect(saved).toMatchObject({ id: 'dp-pv', invert: true })
    expect(Object.keys(saved).filter((k) => k.startsWith('secondary_'))).toEqual([])
  })

  it('translates the formerly hardcoded config texts', () => {
    const w = mount(EnergieflussConfig, {
      props: { modelValue: { label: '', entities: [node('dp-pv')] } },
      global: { plugins: [makeI18n('en')], stubs: { DataPointPicker: true, IconPicker: true } },
    })

    const placeholders = w.findAll('input[type="text"]').map((i) => i.attributes('placeholder'))
    expect(placeholders).toContain('e.g. Energy flow')
    expect(placeholders).toContain('Label (e.g. PV system)')
    expect(w.text()).toContain('Icon')
  })
})
