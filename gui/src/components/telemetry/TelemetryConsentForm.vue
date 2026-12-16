<template>
  <div class="flex flex-col gap-4" data-testid="telemetry-consent-form">
    <div class="flex items-start gap-2">
      <p class="flex-1 text-sm text-slate-600 dark:text-slate-300">{{ $t('telemetry.consent.intro') }}</p>
      <HelpButton help-id="settings-telemetry" />
    </div>
    <TelemetryToggles :basic="basic" :features="features" :disabled="saving" @change="onChange" />
    <TelemetryPreview :features="features" />
    <p class="text-xs text-slate-500">{{ $t('telemetry.consent.revocable') }}</p>
    <p v-if="error" class="text-xs text-red-500" data-testid="telemetry-consent-error">{{ $t('telemetry.saveError') }}</p>
    <!-- Both answers carry the same weight: a refusal must be as easy as consent. -->
    <div class="flex items-center justify-end gap-3 flex-wrap">
      <slot name="actions" />
      <button type="button" class="btn-secondary" :disabled="saving" data-testid="telemetry-decline" @click="save(false, false)">
        {{ $t('telemetry.consent.decline') }}
      </button>
      <button type="button" class="btn-secondary" :disabled="saving || !basic" data-testid="telemetry-accept" @click="save(true, features)">
        {{ $t('telemetry.consent.accept') }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import TelemetryPreview from '@/components/telemetry/TelemetryPreview.vue'
import TelemetryToggles from '@/components/telemetry/TelemetryToggles.vue'
import { useTelemetryStore } from '@/stores/telemetry'

const emit = defineEmits(['done'])

const store    = useTelemetryStore()
const basic    = ref(false)
const features = ref(false)
const saving   = ref(false)
const error    = ref(false)

function onChange(choice) {
  basic.value = choice.basic
  features.value = choice.features
}

async function save(basicConsent, featuresConsent) {
  saving.value = true
  error.value = false
  try {
    await store.saveConsent(basicConsent, featuresConsent)
    emit('done')
  } catch {
    error.value = true
  } finally {
    saving.value = false
  }
}
</script>
