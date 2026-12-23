import { describe, it, expect, vi, afterEach } from 'vitest'
import { CONFETTI_COLORS, createParticles, drawParticle, prefersReducedMotion, stepParticles } from '@/utils/confetti'

const fixedRandom = (...values) => {
  let i = 0
  return () => values[i++ % values.length]
}

function fakeContext() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    translate: vi.fn(),
    rotate: vi.fn(),
    fillRect: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    stroke: vi.fn(),
  }
}

describe('createParticles', () => {
  it('starts every particle at the origin, moving upwards', () => {
    const particles = createParticles(50, { x: 100, y: 200 })
    expect(particles).toHaveLength(50)
    for (const p of particles) {
      expect(p).toMatchObject({ x: 100, y: 200, age: 0 })
      expect(p.vy).toBeLessThan(0)
      expect(CONFETTI_COLORS).toContain(p.color)
    }
  })

  it('makes tiny bridges and paper pieces', () => {
    const [bridge] = createParticles(1, { x: 0, y: 0 }, fixedRandom(0.1))
    const [piece] = createParticles(1, { x: 0, y: 0 }, fixedRandom(0.9))
    expect(bridge.shape).toBe('bridge')
    expect(piece.shape).toBe('piece')
  })
})

describe('stepParticles', () => {
  it('moves particles and lets gravity pull them down', () => {
    const [p] = createParticles(1, { x: 0, y: 0 }, fixedRandom(0.5))
    const vy = p.vy
    const alive = stepParticles([p], 1, 1000)
    expect(alive).toEqual([p])
    expect(p.vy).toBeGreaterThan(vy)
    expect(p.y).toBeLessThan(0)
    expect(p.age).toBe(1)
  })

  it('drops particles that fell below the floor', () => {
    const [p] = createParticles(1, { x: 0, y: 500 }, fixedRandom(0.5))
    expect(stepParticles([p], 1, 100)).toEqual([])
  })

  it('drops particles that burnt out', () => {
    const [p] = createParticles(1, { x: 0, y: 0 }, fixedRandom(0.5))
    p.age = 1000
    expect(stepParticles([p], 1, 10_000)).toEqual([])
  })
})

describe('drawParticle', () => {
  it('draws a bridge as deck, pylons and cables', () => {
    const ctx = fakeContext()
    const [p] = createParticles(1, { x: 5, y: 6 }, fixedRandom(0.1))
    drawParticle(ctx, p)
    expect(ctx.translate).toHaveBeenCalledWith(5, 6)
    expect(ctx.fillRect).toHaveBeenCalledTimes(3)
    expect(ctx.stroke).toHaveBeenCalledOnce()
    expect(ctx.globalAlpha).toBe(1)
    expect(ctx.restore).toHaveBeenCalledOnce()
  })

  it('draws a paper piece as one rectangle and fades it with age', () => {
    const ctx = fakeContext()
    const [p] = createParticles(1, { x: 0, y: 0 }, fixedRandom(0.9))
    p.age = 130
    drawParticle(ctx, p)
    expect(ctx.fillRect).toHaveBeenCalledOnce()
    expect(ctx.stroke).not.toHaveBeenCalled()
    expect(ctx.globalAlpha).toBeCloseTo(0.5)
  })
})

describe('prefersReducedMotion', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('follows the reduced-motion media query', () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    expect(prefersReducedMotion()).toBe(true)
    vi.stubGlobal('matchMedia', () => ({ matches: false }))
    expect(prefersReducedMotion()).toBe(false)
  })

  it('assumes motion is fine when the browser has no matchMedia', () => {
    vi.stubGlobal('matchMedia', undefined)
    expect(prefersReducedMotion()).toBe(false)
  })
})
