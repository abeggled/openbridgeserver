import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

// Lets a test deliver the reordered list exactly like vue-draggable-plus does.
vi.mock('vue-draggable-plus', () => ({
  VueDraggable: {
    name: 'VueDraggableStub',
    props: ['modelValue'],
    emits: ['update:modelValue'],
    template: '<div><slot /></div>',
  },
}))

import MathRulesConfig from '@/components/logic/MathRulesConfig.vue'

const R = (id, expression) => ({ id, expression })
const RULES = [R('a', 'in1 + in2'), R('b', 'x * in3'), R('c', 'x + 2')]

// Applies every update like the config panel does.
function mountCfg(data = {}) {
  const w = mount(MathRulesConfig, {
    props: { data, description: 'Beschreibung', onUpdate: next => w.setProps({ data: next }) },
  })
  return w
}
const get = (w, id) => w.find(`[data-testid="${id}"]`)
const stored = w => JSON.parse(w.props('data').rules)
const expressions = w => w.findAll('[data-testid^="math-rule-expression-"]').map(i => i.element.value)
const drop = (w, rows) => w.findComponent({ name: 'VueDraggableStub' }).vm.$emit('update:modelValue', rows)

describe('MathRulesConfig', () => {
  it('starts with the default rule, which cannot be deleted', () => {
    const w = mountCfg()
    expect(w.text()).toContain('Beschreibung')
    expect(expressions(w)).toEqual(['in1 + in2'])
    expect(get(w, 'math-rule-remove-0').element.disabled).toBe(true)
    expect(get(w, 'math-rule-issue-0').exists()).toBe(false)
  })

  it('adds, edits and deletes rules', async () => {
    const w = mountCfg({ label: 'Summe', rules: [R('r2', 'in1')] })
    await get(w, 'math-rule-add').trigger('click')
    expect(stored(w)).toEqual([R('r2', 'in1'), R('r3', 'x')])
    await get(w, 'math-rule-remove-0').trigger('click')
    // "r2" is free again, "r3" must not be reused.
    await get(w, 'math-rule-add').trigger('click')
    await get(w, 'math-rule-add').trigger('click')
    expect(stored(w).map(r => r.id)).toEqual(['r3', 'r2', 'r4'])
    await get(w, 'math-rule-expression-0').setValue('in2 * 2')
    expect(stored(w)[0]).toEqual(R('r3', 'in2 * 2'))
    expect(w.props('data').label).toBe('Summe')
  })

  it('checks the text while typing but stores it only when the field is left', async () => {
    const w = mountCfg({ rules: [R('a', 'in1'), R('b', 'x')] })
    const field = get(w, 'math-rule-expression-1')
    // setValue() would fire "change" as well.
    const type = text => { field.element.value = text; return field.trigger('input') }
    await type('x * in3')
    expect(w.emitted('update')).toBeUndefined()
    expect(field.element.value).toBe('x * in3')
    expect(get(w, 'math-rule-issue-1').text()).toContain('in3')
    expect(get(w, 'math-rule-expression-0').element.value).toBe('in1')
    await type('x * in2')
    await field.trigger('change')
    expect(w.emitted('update')).toHaveLength(1)
    expect(stored(w)[1]).toEqual(R('b', 'x * in2'))
    expect(get(w, 'math-rule-issue-1').exists()).toBe(false)
  })

  it('drops text that was typed and restored, so it cannot appear in another rule', async () => {
    const w = mountCfg({ rules: [R('r1', 'in1'), R('r2', 'in2')] })
    const field = get(w, 'math-rule-expression-1')
    // Restored text fires no "change", only "blur".
    await field.trigger('input')
    await field.trigger('blur')
    await get(w, 'math-rule-remove-1').trigger('click')
    await get(w, 'math-rule-add').trigger('click')
    expect(expressions(w)).toEqual(['in1', 'x'])
  })

  it('skips an id that is taken further up', async () => {
    const w = mountCfg({ rules: [R('r2', 'in1')] })
    await get(w, 'math-rule-add').trigger('click')
    expect(stored(w).map(r => r.id)).toEqual(['r2', 'r3'])
  })

  it('keeps the dragged order and renumbers, also after reopening', async () => {
    const w = mountCfg({ input_count: 3, rules: RULES })
    await drop(w, [RULES[0], RULES[2], RULES[1]])
    await flushPromises()
    expect(expressions(w)).toEqual(['in1 + in2', 'x + 2', 'x * in3'])
    expect(get(w, 'math-rule-position-1').text()).toBe('2')
    expect(expressions(mountCfg(w.props('data')))).toEqual(['in1 + in2', 'x + 2', 'x * in3'])
  })

  it('shows x in the first rule as invalid after moving', async () => {
    const w = mountCfg({ input_count: 3, rules: RULES })
    expect(w.find('[data-testid^="math-rule-issue-"]').exists()).toBe(false)
    await drop(w, [RULES[1], RULES[0], RULES[2]])
    await flushPromises()
    expect(get(w, 'math-rule-issue-0').text()).toContain('Regel 2')
    expect(get(w, 'math-rule-expression-0').attributes('aria-invalid')).toBe('true')
    expect(get(w, 'math-rule-issue-1').exists()).toBe(false)
  })

  it('shows a removed input at its rule after reducing the input count', async () => {
    const w = mountCfg({ input_count: 3, rules: RULES })
    await get(w, 'math-rules-input-count').setValue('2')
    expect(w.props('data').input_count).toBe(2)
    expect(get(w, 'math-rule-issue-1').text()).toContain('in3')
    expect(get(w, 'math-rule-issue-0').exists()).toBe(false)
  })

  it('corrects an input count out of range in the field, too', async () => {
    const w = mountCfg({ input_count: 20 })
    await get(w, 'math-rules-input-count').setValue('50')
    expect(w.props('data').input_count).toBe(20)
    expect(get(w, 'math-rules-input-count').element.value).toBe('20')
  })
})

describe('NodeConfigPanel math_rules', () => {
  beforeEach(() => {
    vi.resetModules()
    vi.doMock('@/api/client', () => ({ dpApi: {}, searchApi: {}, securityApi: {}, authApi: {} }))
  })
  afterEach(() => { vi.doUnmock('@/api/client') })

  it('renders the rule editor and forwards its updates', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const { default: NodeConfigPanel } = await import('@/components/logic/NodeConfigPanel.vue')
    const w = mount(NodeConfigPanel, {
      props: { node: { id: 'n1', type: 'math_rules', data: { input_count: 2 } }, nodeTypes: [{ type: 'math_rules', label: 'x' }] },
      global: { plugins: [pinia] },
    })
    await get(w, 'math-rule-add').trigger('click')
    const update = w.emitted('update').at(-1)[0]
    expect(update.input_count).toBe(2)
    expect(JSON.parse(update.rules)).toHaveLength(2)

    // Another block gets its own editor: no text left over from this one.
    const field = get(w, 'math-rule-expression-0')
    field.element.value = 'in2 / 3'
    await field.trigger('input')
    await w.setProps({ node: { id: 'n2', type: 'math_rules', data: { rules: [R('r1', 'in1 * 5')] } } })
    expect(expressions(w)).toEqual(['in1 * 5'])
  })
})
