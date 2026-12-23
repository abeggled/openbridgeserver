<template>
  <canvas
    v-show="running"
    ref="canvasRef"
    class="fixed inset-0 pointer-events-none z-50"
    aria-hidden="true"
    data-testid="logo-confetti"
  />
</template>

<script setup>
import { ref, onBeforeUnmount } from 'vue'
import { createParticles, drawParticle, prefersReducedMotion, stepParticles } from '@/utils/confetti'

const PARTICLE_COUNT = 140
const FRAME_MS = 1000 / 60

const canvasRef = ref(null)
const running = ref(false)

let particles = []
let frameId = null
let lastTime = null

function stop() {
  if (frameId !== null) cancelAnimationFrame(frameId)
  frameId = null
  lastTime = null
  particles = []
  running.value = false
}

function frame(time) {
  const canvas = canvasRef.value
  const ctx = canvas?.getContext('2d')
  if (!ctx) {
    stop()
    return
  }
  const frames = lastTime === null ? 1 : Math.min((time - lastTime) / FRAME_MS, 4)
  lastTime = time
  particles = stepParticles(particles, frames, canvas.height + 40)
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  for (const p of particles) drawParticle(ctx, p)
  if (particles.length === 0) {
    stop()
    return
  }
  frameId = requestAnimationFrame(frame)
}

// Burst from the centre of `originEl`. Returns whether an animation started.
function burst(originEl) {
  if (!originEl || prefersReducedMotion()) return false
  const canvas = canvasRef.value
  const rect = originEl.getBoundingClientRect()
  canvas.width = window.innerWidth
  canvas.height = window.innerHeight
  particles = particles.concat(createParticles(PARTICLE_COUNT, {
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2,
  }))
  running.value = true
  if (frameId === null) frameId = requestAnimationFrame(frame)
  return true
}

onBeforeUnmount(stop)

defineExpose({ burst })
</script>
