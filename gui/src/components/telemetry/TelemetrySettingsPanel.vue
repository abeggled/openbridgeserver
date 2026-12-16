<template>
  <div class="card" data-testid="telemetry-settings">
    <div class="card-header">
      <h3 class="font-semibold text-sm text-slate-800 dark:text-slate-100">{{ $t('telemetry.title') }}</h3>
      <HelpButton help-id="settings-telemetry" />
    </div>
    <div class="card-body flex flex-col gap-4">
      <div v-if="!status && store.loadError" class="flex items-center gap-3 text-xs text-red-500" data-testid="telemetry-load-error">
        <span>{{ $t('telemetry.loadError') }}</span>
        <button class="btn-secondary btn-sm" data-testid="telemetry-retry" @click="store.load()">{{ $t('telemetry.retry') }}</button>
      </div>
      <div v-else-if="!status" class="flex justify-center py-4"><Spinner /></div>
      <template v-else>
        <p class="text-sm text-slate-600 dark:text-slate-300">{{ $t('telemetry.consent.intro') }}</p>
        <p v-if="status.config_locked" class="text-xs text-amber-600 dark:text-amber-400" data-testid="telemetry-locked">{{ $t('telemetry.locked') }}</p>
        <template v-else>
          <TelemetryToggles
            :basic="status.basic_consent === true"
            :features="status.features_consent === true"
            :disabled="busy"
            @change="run(() => store.saveConsent($event.basic, $event.features))"
          />
          <dl v-if="status.installation_id" class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm">
            <dt class="text-slate-500">{{ $t('telemetry.installationId') }}</dt>
            <dd class="flex items-center gap-3 flex-wrap">
              <span class="font-mono text-slate-700 dark:text-slate-200 break-all" data-testid="telemetry-id">{{ status.installation_id }}</span>
              <button class="btn-secondary btn-sm" :disabled="busy" data-testid="telemetry-reset-id" @click="run(() => store.resetId())">{{ $t('telemetry.resetId') }}</button>
            </dd>
            <dt class="text-slate-500">{{ $t('telemetry.lastSent') }}</dt>
            <dd class="text-slate-700 dark:text-slate-200" data-testid="telemetry-last-sent">{{ status.last_sent_at ? fmtDateTime(status.last_sent_at) : $t('telemetry.never') }}</dd>
            <dt class="text-slate-500">{{ $t('telemetry.endpoint') }}</dt>
            <dd class="font-mono text-slate-700 dark:text-slate-200 break-all">{{ status.endpoint }}</dd>
          </dl>
          <p v-if="error" class="text-xs text-red-500" data-testid="telemetry-save-error">{{ $t('telemetry.saveError') }}</p>
          <TelemetryPreview :features="status.features_consent === true" :revision="status.installation_id ?? ''" />
        </template>
      </template>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import Spinner from '@/components/ui/Spinner.vue'
import TelemetryPreview from '@/components/telemetry/TelemetryPreview.vue'
import TelemetryToggles from '@/components/telemetry/TelemetryToggles.vue'
import { useTz } from '@/composables/useTz'
import { useTelemetryStore } from '@/stores/telemetry'

const store  = useTelemetryStore()
const status = computed(() => store.status)
const busy   = ref(false)
const error  = ref(false)
const { fmtDateTime } = useTz()

async function run(action) {
  busy.value = true
  error.value = false
  try {
    await action()
  } catch {
    error.value = true
  } finally {
    busy.value = false
  }
}

onMounted(() => store.load())
</script>
