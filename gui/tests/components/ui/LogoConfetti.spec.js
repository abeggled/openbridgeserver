import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import LogoConfetti from '@/components/ui/LogoConfetti.vue'

let frames
let ctx

const shown = (wrapper) => wrapper.find('canvas').element.style.display !== 'none'

function runFrame(time) {
  const callback = frames.shift()
  callback(time)
}

function origin() {
  const el = document.createElement('div')
  el.getBoundingClientRect = () => ({ left: 100, top: 50, width: 200, height: 40 })
  return el
}

beforeEach(() => {
  frames = []
  ctx = {
    clearRect: vi.fn(), save: vi.fn(), restore: vi.fn(), translate: vi.fn(), rotate: vi.fn(),
    fillRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
  }
  vi.stubGlobal('requestAnimationFrame', vi.fn((cb) => { frames.push(cb); return frames.length }))
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ctx)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('LogoConfetti', () => {
  it('stays hidden until it bursts', () => {
    const wrapper = mount(LogoConfetti)
    expect(shown(wrapper)).toBe(false)
  })

  it('bursts from the origin and animates until every particle is gone', async () => {
    const wrapper = mount(LogoConfetti, { attachTo: document.body })
    expect(wrapper.vm.burst(origin())).toBe(true)
    await wrapper.vm.$nextTick()
    expect(shown(wrapper)).toBe(true)

    runFrame(1000)
    expect(ctx.clearRect).toHaveBeenCalled()
    expect(ctx.translate).toHaveBeenCalled()

    // time passes in large steps until all particles have fallen or faded
    let time = 1000
    while (frames.length) {
      time += 100
      runFrame(time)
    }
    await wrapper.vm.$nextTick()
    expect(shown(wrapper)).toBe(false)
    wrapper.unmount()
  })

  it('adds a second burst to a running animation', () => {
    const wrapper = mount(LogoConfetti)
    wrapper.vm.burst(origin())
    wrapper.vm.burst(origin())
    expect(requestAnimationFrame).toHaveBeenCalledOnce()
  })

  it('does nothing without an origin', () => {
    const wrapper = mount(LogoConfetti)
    expect(wrapper.vm.burst(null)).toBe(false)
    expect(requestAnimationFrame).not.toHaveBeenCalled()
  })

  it('respects prefers-reduced-motion', () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    const wrapper = mount(LogoConfetti)
    expect(wrapper.vm.burst(origin())).toBe(false)
  })

  it('animates when the browser has no matchMedia', () => {
    vi.stubGlobal('matchMedia', undefined)
    const wrapper = mount(LogoConfetti)
    expect(wrapper.vm.burst(origin())).toBe(true)
  })

  it('stops when the canvas has no 2d context', async () => {
    HTMLCanvasElement.prototype.getContext.mockImplementation(() => null)
    const wrapper = mount(LogoConfetti)
    wrapper.vm.burst(origin())
    runFrame(0)
    await wrapper.vm.$nextTick()
    expect(frames).toHaveLength(0)
    expect(shown(wrapper)).toBe(false)
  })

  it('cancels a running animation on unmount', () => {
    const wrapper = mount(LogoConfetti)
    wrapper.vm.burst(origin())
    wrapper.unmount()
    expect(cancelAnimationFrame).toHaveBeenCalledWith(1)
  })
})
