<template>
  <div class="flex flex-col gap-2">
    <button type="button" class="btn-secondary btn-sm self-start" :aria-expanded="open" data-testid="telemetry-preview-toggle" @click="open = !open">
      {{ open ? $t('telemetry.preview.hide') : $t('telemetry.preview.show') }}
    </button>
    <template v-if="open">
      <p v-if="error" class="text-xs text-red-500" data-testid="telemetry-preview-error">{{ $t('telemetry.preview.error') }}</p>
      <template v-else-if="payload">
        <p v-if="!payload.installation_id" class="text-xs text-slate-500" data-testid="telemetry-preview-no-id">{{ $t('telemetry.preview.noId') }}</p>
        <pre class="text-xs font-mono p-3 rounded-lg overflow-x-auto bg-slate-100 dark:bg-slate-900/60 text-slate-700 dark:text-slate-200" data-testid="telemetry-preview-json">{{ JSON.stringify(payload, null, 2) }}</pre>
      </template>
    </template>
  </div>
</template>

<script setup>
import { ref, watch } from 'vue'
import { telemetryApi } from '@/api/client'

const props = defineProps({
  // Show the payload with feature usage? The consent form previews a choice before it is saved.
  features: { type: Boolean, required: true },
  // Changes whenever the payload does, after an ID reset: reads it again.
  revision: { type: String, default: '' },
})

const open    = ref(false)
const payload = ref(null)
const error   = ref(false)
let requests  = 0

watch([open, () => props.features, () => props.revision], async () => {
  if (!open.value) return
  const request = ++requests
  try {
    const { data } = await telemetryApi.preview(props.features)
    if (request !== requests) return
    payload.value = data
    error.value = false
  } catch {
    if (request === requests) error.value = true
  }
})
</script>
