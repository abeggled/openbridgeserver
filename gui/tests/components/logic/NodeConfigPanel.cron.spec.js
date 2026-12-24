import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const validateCron = vi.fn()

beforeEach(() => {
  vi.resetModules()
  validateCron.mockReset()
  validateCron.mockResolvedValue({ data: { valid: true, error: null, next_runs: [] } })
  vi.doMock('@/api/client', () => ({
    logicApi:    { validateCron },
    dpApi:       { list: vi.fn().mockResolvedValue({ data: { items: [] } }) },
    searchApi:   { search: vi.fn().mockResolvedValue({ data: { items: [] } }) },
    securityApi: { checkUrlTarget: vi.fn(), addUrlTarget: vi.fn() },
    authApi:     { login: vi.fn(), me: vi.fn() },
  }))
})

afterEach(() => { vi.doUnmock('@/api/client') })

// A Trigger block whose data has no cron setting at all.
const NO_CRON = Symbol('no cron')

async function mountCron(cronExpr = '0 7 * * *', extraData = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const { useAuthStore } = await import('@/stores/auth')
  useAuthStore().user = { id: 'u1', username: 'admin', is_admin: true }
  const mod = await import('@/components/logic/NodeConfigPanel.vue')
  return mount(mod.default, {
    props: {
      node: { id: 'c1', type: 'timer_cron', data: cronExpr === NO_CRON ? { ...extraData } : { cron: cronExpr, ...extraData } },
      nodeTypes: [{ type: 'timer_cron', label: 'Timer/Cron', description: 'Zeitgesteuert' }],
      nodeOutputs: {},
    },
    global: { plugins: [pinia] },
    attachTo: document.body,
  })
}

// ─── mount & initial state ────────────────────────────────────────────────────

describe('NodeConfigPanel timer_cron — mount', () => {
  it('shows cron section with preset select', async () => {
    const w = await mountCron()
    await flushPromises()
    expect(w.text()).toContain('Vorgefertigte Zeitpläne')
    w.unmount()
  })

  it('populates cron fields from initial cron expression on mount', async () => {
    const w = await mountCron('30 8 * * 1-5')
    await flushPromises()

    // The 6 cron field inputs are inside .cron-grid, the second first (#1567)
    const inputs = w.findAll('.cron-grid input')
    expect(inputs).toHaveLength(6)
    expect(inputs[0].element.value).toBe('')   // sec: empty for 5 fields
    expect(inputs[1].element.value).toBe('30') // min
    expect(inputs[2].element.value).toBe('8')  // hour
    expect(inputs[5].element.value).toBe('1-5') // weekday
    w.unmount()
  })

  it('shows the raw cron expression in the expr input', async () => {
    const w = await mountCron('*/5 * * * *')
    await flushPromises()

    // Raw expr input has font-mono but NOT text-center (cron grid inputs have text-center)
    const exprInput = w.findAll('input').find(i =>
      i.classes().includes('font-mono') && !i.classes().includes('text-center')
    )
    expect(exprInput.element.value).toBe('*/5 * * * *')
    w.unmount()
  })
})

// ─── preset selection ─────────────────────────────────────────────────────────

describe('NodeConfigPanel timer_cron — preset selection', () => {
  it('selecting a preset updates cron and emits update', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()

    const presetSelect = w.find('select')
    await presetSelect.setValue('* * * * *')
    await presetSelect.trigger('change')
    await flushPromises()

    const updates = w.emitted('update')
    expect(updates).toBeTruthy()
    expect(updates.at(-1)[0].cron).toBe('* * * * *')
    w.unmount()
  })

  it('selecting a preset also updates the cron field inputs', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()

    const presetSelect = w.find('select')
    await presetSelect.setValue('*/15 * * * *')
    await presetSelect.trigger('change')
    await flushPromises()

    const inputs = w.findAll('.cron-grid input')
    expect(inputs[1].element.value).toBe('*/15')
    expect(inputs[2].element.value).toBe('*')
    w.unmount()
  })

  it('shows cronDescription when a known preset is selected', async () => {
    // '* * * * *' has label "Jede Minute"
    const w = await mountCron('* * * * *')
    await flushPromises()
    // The cronDescription computed should find the label for this preset
    expect(w.text()).toContain('Minute')
    w.unmount()
  })
})

// ─── field editing ───────────────────────────────────────────────────────────

describe('NodeConfigPanel timer_cron — field editing', () => {
  it('changing the minute field updates the cron expression and emits update', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()

    const inputs = w.findAll('.cron-grid input')
    const minInput = inputs[1]
    await minInput.setValue('30')
    await minInput.trigger('input')
    await flushPromises()

    const updates = w.emitted('update')
    expect(updates).toBeTruthy()
    const lastCron = updates.at(-1)[0].cron
    expect(lastCron.startsWith('30')).toBe(true)
    w.unmount()
  })

  it('changing the hour field updates the full cron expr', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()

    const inputs = w.findAll('.cron-grid input')
    await inputs[2].setValue('12')
    await inputs[2].trigger('input')
    await flushPromises()

    const updates = w.emitted('update')
    expect(updates.at(-1)[0].cron).toContain('12')
    w.unmount()
  })
})

// ─── raw expr input ───────────────────────────────────────────────────────────

describe('NodeConfigPanel timer_cron — raw expression input', () => {
  function findExprInput(w) {
    // Raw expr input: font-mono, but NOT text-center (cron grid inputs have text-center)
    return w.findAll('input').find(i =>
      i.classes().includes('font-mono') && !i.classes().includes('text-center')
    )
  }

  it('typing in raw expression input updates cron fields', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()

    await findExprInput(w).setValue('5 9 * * 2')
    await findExprInput(w).trigger('change')
    await flushPromises()

    const inputs = w.findAll('.cron-grid input')
    expect(inputs[1].element.value).toBe('5')
    expect(inputs[2].element.value).toBe('9')
    expect(inputs[5].element.value).toBe('2')
    w.unmount()
  })

  it('typing in raw expression emits update', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()

    await findExprInput(w).setValue('0 8 * * 1')
    await findExprInput(w).trigger('change')
    await flushPromises()

    expect(w.emitted('update')).toBeTruthy()
    expect(w.emitted('update').at(-1)[0].cron).toBe('0 8 * * 1')
    w.unmount()
  })
})

// ─── seconds field (#1567) ───────────────────────────────────────────────────

describe('NodeConfigPanel timer_cron — seconds field', () => {
  it('a 6-field expression fills the seconds field first', async () => {
    const w = await mountCron('30 0 7 * * 1-5')
    await flushPromises()
    const inputs = w.findAll('.cron-grid input')
    expect(inputs.map(i => i.element.value)).toEqual(['30', '0', '7', '*', '*', '1-5'])
    w.unmount()
  })

  it('a second makes 6 fields with the second first, clearing it 5 fields', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()
    const sec = w.findAll('.cron-grid input')[0]
    await sec.setValue('15')
    await sec.trigger('input')
    expect(w.emitted('update').at(-1)[0].cron).toBe('15 0 7 * * *')
    await sec.setValue('  ')
    await sec.trigger('input')
    expect(w.emitted('update').at(-1)[0].cron).toBe('0 7 * * *')
    w.unmount()
  })

  it('an empty minute field becomes *', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()
    const min = w.findAll('.cron-grid input')[1]
    await min.setValue('')
    await min.trigger('input')
    expect(w.emitted('update').at(-1)[0].cron).toBe('* 7 * * *')
    w.unmount()
  })

  it('an expression with neither 5 nor 6 fields leaves the fields alone', async () => {
    const w = await mountCron('0 7 * * *')
    await flushPromises()
    const expr = w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
    await expr.setValue('0 7 * *')
    await expr.trigger('change')
    expect(w.findAll('.cron-grid input').map(i => i.element.value)).toEqual(['', '0', '7', '*', '*', '*'])
    w.unmount()
  })
})

// ─── live check against the backend (#1567) ──────────────────────────────────

describe('NodeConfigPanel timer_cron — live check', () => {
  afterEach(() => { vi.useRealTimers() })

  async function mountChecked(expr, response) {
    vi.useFakeTimers()
    if (response instanceof Error) validateCron.mockRejectedValue(response)
    else if (response) validateCron.mockResolvedValue({ data: response })
    const w = await mountCron(expr)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()
    return w
  }

  it('lists the next runs of a valid expression', async () => {
    const w = await mountChecked('0 7 * * *', { valid: true, error: null, next_runs: ['2026-12-23T07:00:00+01:00', '2026-12-24T07:00:00+01:00'] })
    expect(validateCron).toHaveBeenCalledWith('0 7 * * *')
    const runs = w.find('[data-testid="cron-next-runs"]')
    expect(runs.text()).toContain('Nächste Ausführungen')
    expect(runs.findAll('li').map(li => li.text())).toEqual(['2026-12-23 07:00:00', '2026-12-24 07:00:00'])
    expect(w.find('[data-testid="cron-error"]').exists()).toBe(false)
    w.unmount()
  })

  it('tells both occurrences of a repeated wall clock time apart by their UTC offset', async () => {
    const runs = ['2027-10-31T02:30:00+02:00', '2027-10-31T02:30:00+01:00', '2027-11-01T02:30:00+01:00']
    const w = await mountChecked('30 2 * * *', { valid: true, error: null, next_runs: runs })
    const rows = w.findAll('[data-testid="cron-next-runs"] li').map(li => li.text())
    expect(rows).toEqual(['2027-10-31 02:30:00 (UTC+02:00)', '2027-10-31 02:30:00 (UTC+01:00)', '2027-11-01 02:30:00'])
    w.unmount()
  })

  it('names the field of an invalid expression', async () => {
    const w = await mountChecked('0 0 32 * *', { valid: false, error: { code: 'outOfRange', message: 'x', field: 'day', token: '32' }, next_runs: [] })
    expect(w.find('[data-testid="cron-error"]').text()).toBe('Tag: „32“ liegt außerhalb des erlaubten Bereichs.')
    w.unmount()
  })

  it('shows an error without a field', async () => {
    const w = await mountChecked('0 0 31 2 *', { valid: false, error: { code: 'noFutureMatch', message: 'x', field: null, token: null }, next_runs: [] })
    expect(w.find('[data-testid="cron-error"]').text()).toContain('nie mehr')
    w.unmount()
  })

  it('falls back to the backend message for an unknown code', async () => {
    const w = await mountChecked('0 7 * * *', { valid: false, error: { code: 'brandNew', message: 'backend says no' }, next_runs: [] })
    expect(w.find('[data-testid="cron-error"]').text()).toBe('backend says no')
    w.unmount()
  })

  it('shows nothing when the check fails', async () => {
    const w = await mountChecked('0 7 * * *', new Error('offline'))
    expect(w.find('[data-testid="cron-error"]').exists()).toBe(false)
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(false)
    w.unmount()
  })

  it('checks the default expression of a block without the setting', async () => {
    const w = await mountChecked(NO_CRON, null)
    expect(validateCron).toHaveBeenCalledWith('0 7 * * *')
    w.unmount()
  })

  it('checks an empty expression as it is, like the scheduler does', async () => {
    const w = await mountChecked('', null)
    expect(validateCron).toHaveBeenCalledWith('')
    w.unmount()
  })

  it('checks an expression the user emptied, not the default', async () => {
    const w = await mountChecked('0 8 * * *', null)
    const expr = w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
    await expr.setValue('')
    await expr.trigger('change')
    await vi.advanceTimersByTimeAsync(300)
    expect(w.emitted('update').at(-1)[0].cron).toBe('')
    expect(validateCron).toHaveBeenLastCalledWith('')
    w.unmount()
  })

  it('drops the shown result as soon as the expression changes', async () => {
    const w = await mountChecked('0 7 * * *', { valid: true, error: null, next_runs: ['2026-12-24T07:00:00+01:00'] })
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(true)
    const expr = w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
    await expr.setValue('0 7 * *')
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(false)
    w.unmount()
  })

  it('ignores an answer that arrives during the delay before the next check', async () => {
    vi.useFakeTimers()
    let respond
    validateCron.mockImplementationOnce(() => new Promise(resolve => { respond = resolve }))
    const w = await mountCron()
    await vi.advanceTimersByTimeAsync(300)
    expect(validateCron).toHaveBeenCalledTimes(1)
    const expr = w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
    await expr.setValue('0 7 * *')
    respond({ data: { valid: true, error: null, next_runs: ['2026-12-24T07:00:00+01:00'] } })
    await flushPromises()
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(false)
    w.unmount()
  })

  it('debounces typing and keeps only the answer to the latest expression', async () => {
    const w = await mountChecked('0 7 * * *', null)
    validateCron.mockClear()
    let resolveFirst
    validateCron
      .mockImplementationOnce(() => new Promise(resolve => { resolveFirst = resolve }))
      .mockResolvedValueOnce({ data: { valid: false, error: { code: 'fieldCount', message: 'x' }, next_runs: [] } })
    const expr = w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
    await expr.setValue('0 8 * * *')
    await vi.advanceTimersByTimeAsync(100)
    await expr.setValue('0 9 * * *')
    await vi.advanceTimersByTimeAsync(300)
    expect(validateCron).toHaveBeenCalledTimes(1)
    expect(validateCron).toHaveBeenLastCalledWith('0 9 * * *')
    await expr.setValue('0 9 * *')
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()
    resolveFirst({ data: { valid: true, error: null, next_runs: ['2026-12-23T09:00:00+01:00'] } })
    await flushPromises()
    expect(w.find('[data-testid="cron-error"]').exists()).toBe(true)
    w.unmount()
  })

  it('ignores a failed answer to an older expression', async () => {
    const w = await mountChecked('0 7 * * *', null)
    let rejectFirst
    validateCron
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectFirst = reject }))
      .mockResolvedValueOnce({ data: { valid: true, error: null, next_runs: ['2026-12-23T09:00:00+01:00'] } })
    const expr = w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
    await expr.setValue('0 8 * * *')
    await vi.advanceTimersByTimeAsync(300)
    await expr.setValue('0 9 * * *')
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()
    rejectFirst(new Error('late'))
    await flushPromises()
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(true)
    w.unmount()
  })

  it('does not check a block that is no Trigger', async () => {
    vi.useFakeTimers()
    const pinia = createPinia()
    setActivePinia(pinia)
    const { useAuthStore } = await import('@/stores/auth')
    useAuthStore().user = { id: 'u1', username: 'admin', is_admin: true }
    const mod = await import('@/components/logic/NodeConfigPanel.vue')
    const w = mount(mod.default, {
      props: { node: { id: 'n1', type: 'and', data: {} }, nodeTypes: [{ type: 'and', label: 'AND' }], nodeOutputs: {} },
      global: { plugins: [pinia] },
    })
    await vi.advanceTimersByTimeAsync(300)
    expect(validateCron).not.toHaveBeenCalled()
    w.unmount()
  })
})

// ─── expression croniter 6.2 rejected (#1567 review) ──────────────────────────

describe('NodeConfigPanel timer_cron — expression rejected before the cron dialect', () => {
  const REJECTED = '0 7 12 * * mon'
  const RUNS = { valid: true, error: null, next_runs: ['2026-12-28T12:07:00+01:00'] }

  function exprInput(w) {
    return w.findAll('input').find(i => i.classes().includes('font-mono') && !i.classes().includes('text-center'))
  }

  it('says that the Trigger stays off instead of listing runs', async () => {
    validateCron.mockResolvedValue({ data: RUNS })
    const w = await mountCron(REJECTED, { cron_rejected: REJECTED })
    await flushPromises()
    expect(w.find('[data-testid="cron-rejected"]').text()).toContain('bleibt aus, bis du den Ausdruck änderst')
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(false)
    w.unmount()
  })

  it('schedules a corrected expression again', async () => {
    vi.useFakeTimers()
    validateCron.mockResolvedValue({ data: RUNS })
    const w = await mountCron(REJECTED, { cron_rejected: REJECTED })
    await flushPromises()
    await exprInput(w).setValue('0 7 12 * * 1')
    await exprInput(w).trigger('change')
    await vi.advanceTimersByTimeAsync(300)
    await flushPromises()
    expect(w.find('[data-testid="cron-rejected"]').exists()).toBe(false)
    expect(w.find('[data-testid="cron-next-runs"]').exists()).toBe(true)
    w.unmount()
    vi.useRealTimers()
  })

  it('is no hint for an expression that was never rejected', async () => {
    const w = await mountCron(REJECTED)
    await flushPromises()
    expect(w.find('[data-testid="cron-rejected"]').exists()).toBe(false)
    w.unmount()
  })
})
