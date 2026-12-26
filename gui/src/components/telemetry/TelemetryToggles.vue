<template>
  <div class="flex flex-col gap-3">
    <label class="flex items-start gap-3 cursor-pointer">
      <input
        type="checkbox" class="mt-1" :checked="basic" :disabled="disabled" data-testid="telemetry-basic"
        @change="change($event.target, $event.target.checked, false)"
      />
      <span class="flex flex-col gap-0.5">
        <span class="text-sm font-medium text-slate-800 dark:text-slate-100">{{ $t('telemetry.basic.label') }}</span>
        <span class="text-xs text-slate-500">{{ $t('telemetry.basic.hint') }}</span>
      </span>
    </label>
    <label class="flex items-start gap-3" :class="basic ? 'cursor-pointer' : 'opacity-60'">
      <input
        type="checkbox" class="mt-1" :checked="features" :disabled="disabled || !basic" data-testid="telemetry-features"
        @change="change($event.target, true, $event.target.checked)"
      />
      <span class="flex flex-col gap-0.5">
        <span class="text-sm font-medium text-slate-800 dark:text-slate-100">{{ $t('telemetry.features.label') }}</span>
        <span class="text-xs text-slate-500">{{ $t('telemetry.features.hint') }}</span>
      </span>
    </label>
  </div>
</template>

<script setup>
import { nextTick } from 'vue'

const props = defineProps({
  basic:    { type: Boolean, required: true },
  features: { type: Boolean, required: true },
  disabled: { type: Boolean, default: false },
})
const emit = defineEmits(['change'])

// Feature usage needs the basic consent: switching basic off takes it along.
// The checkbox shows what the parent holds, never a state that was not saved —
// Vue does not re-render an unchanged prop, so put the box back by hand.
async function change(box, basic, features) {
  const name = box.dataset.testid === 'telemetry-basic' ? 'basic' : 'features'
  emit('change', { basic, features })
  await nextTick()
  box.checked = props[name]
}
</script>
