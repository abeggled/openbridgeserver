// Confetti that bursts out of the open bridge server logo. Pure physics and
// drawing helpers; LogoConfetti.vue owns the canvas and the animation loop.

// The logo's bridge green plus a few festive accents.
export const CONFETTI_COLORS = ['#0f6e56', '#1d9e75', '#5dcaa5', '#f2b134', '#e8604c', '#4a90d9']

const GRAVITY = 0.32
const DRAG = 0.985
const LIFETIME = 260 // frames, about four seconds at 60 fps

// Particles fan out upwards from `origin`. A third of them are tiny bridges,
// the rest plain paper pieces. `random` is injectable for deterministic tests.
export function createParticles(count, origin, random = Math.random) {
  const particles = []
  for (let i = 0; i < count; i++) {
    const angle = -Math.PI / 2 + (random() - 0.5) * Math.PI * 0.9
    const speed = 7 + random() * 9
    particles.push({
      x: origin.x,
      y: origin.y,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed,
      rotation: random() * Math.PI * 2,
      spin: (random() - 0.5) * 0.3,
      size: 6 + random() * 6,
      color: CONFETTI_COLORS[Math.floor(random() * CONFETTI_COLORS.length)],
      shape: random() < 0.35 ? 'bridge' : 'piece',
      age: 0,
    })
  }
  return particles
}

// Advance every particle by `frames` (1 = one 60 fps frame) and drop those
// that burnt out or fell below `floor`.
export function stepParticles(particles, frames, floor) {
  const alive = []
  for (const p of particles) {
    p.vy += GRAVITY * frames
    p.vx *= DRAG ** frames
    p.x += p.vx * frames
    p.y += p.vy * frames
    p.rotation += p.spin * frames
    p.age += frames
    if (p.age < LIFETIME && p.y < floor) alive.push(p)
  }
  return alive
}

// The logo's suspension-bridge mark, scaled to `size` and centred on 0/0.
function drawBridge(ctx, size) {
  const s = size / 62
  ctx.lineWidth = Math.max(1, 2 * s)
  ctx.lineCap = 'round'
  ctx.fillRect(-31 * s, 9 * s, 62 * s, 3.5 * s) // deck
  ctx.fillRect(-21 * s, -19 * s, 3.5 * s, 32 * s) // left pylon
  ctx.fillRect(17.5 * s, -19 * s, 3.5 * s, 32 * s) // right pylon
  ctx.beginPath()
  ctx.moveTo(-31 * s, 11 * s)
  ctx.lineTo(-19.25 * s, -19 * s)
  ctx.lineTo(0, 11 * s)
  ctx.lineTo(19.25 * s, -19 * s)
  ctx.lineTo(31 * s, 11 * s)
  ctx.stroke()
}

export function drawParticle(ctx, p) {
  ctx.save()
  ctx.translate(p.x, p.y)
  ctx.rotate(p.rotation)
  ctx.globalAlpha = Math.max(0, 1 - p.age / LIFETIME)
  ctx.fillStyle = p.color
  ctx.strokeStyle = p.color
  if (p.shape === 'bridge') {
    drawBridge(ctx, p.size * 2.2)
  } else {
    ctx.fillRect(-p.size / 2, -p.size / 4, p.size, p.size / 2)
  }
  ctx.restore()
}

// Whether the user asked the system for less motion; confetti then stays off.
export function prefersReducedMotion() {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
}
