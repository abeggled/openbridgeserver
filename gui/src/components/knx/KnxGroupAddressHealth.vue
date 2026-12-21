<template>
  <div class="flex flex-col gap-2" data-testid="knx-ga-health">
    <div class="flex flex-wrap items-center gap-2 text-xs">
      <Badge :variant="stateVariant" size="xs" data-testid="knx-ga-health-state">{{ stateLabel }}</Badge>
      <Badge v-if="health.check.alarm_active" variant="danger" size="xs" data-testid="knx-ga-health-alarm">{{ t('knxHealth.panel.alarm') }}</Badge>
      <span v-if="monitored" class="text-slate-600 dark:text-slate-300" data-testid="knx-ga-health-method">
        {{ t(methodKey(health.monitoring.method)) }}<template v-if="!health.monitoring.enabled"> · {{ t('knxHealth.ga.paused') }}</template>
      </span>
      <span v-if="health.check.last_error_code" class="text-slate-600 dark:text-slate-300" data-testid="knx-ga-health-cause">
        {{ t(causeKey(health.check.last_error_code), health.check.last_error_params || {}) }}
      </span>
      <span v-if="health.check.last_checked_at" class="text-slate-500 dark:text-slate-400">
        {{ t('knxHealth.ga.lastChecked', { time: fmtDateTime(health.check.last_checked_at) }) }}
      </span>
      <span v-if="health.last_seen_at" class="text-slate-500 dark:text-slate-400" data-testid="knx-ga-health-last-seen">
        {{ t('knxHealth.ga.lastSeen', { time: fmtDateTime(health.last_seen_at), source: health.last_source }) }}
      </span>
      <span class="ml-auto flex flex-wrap gap-1">
        <button type="button" class="btn-ghost btn-sm" data-testid="knx-ga-health-check" :disabled="checking" @click="checkNow">
          {{ checking ? t('knxHealth.panel.checking') : t('knxHealth.panel.checkNow') }}
        </button>
        <button type="button" class="btn-ghost btn-sm" data-testid="knx-ga-health-edit" @click="toggleEditing">
          {{ monitored ? t('knxHealth.ga.edit') : t('knxHealth.ga.monitor') }}
        </button>
      </span>
    </div>
    <div v-if="checkResult" class="text-xs text-slate-600 dark:text-slate-300" data-testid="knx-ga-health-check-result">
      {{ t(causeKey(checkResult.code), checkResult.params || {}) }}
    </div>

    <form
      v-if="editing"
      class="flex flex-col gap-2 rounded-lg border border-slate-200 p-3 dark:border-slate-700"
      data-testid="knx-ga-health-form"
      @submit.prevent="save(monitoringPayload())"
    >
      <label class="flex items-center gap-2 text-sm text-slate-700 dark:text-slate-200">
        <input v-model="form.enabled" type="checkbox" data-testid="knx-ga-health-enabled" />
        {{ t('knxHealth.form.enabled') }}
      </label>
      <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <label class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.form.method') }}
          <select v-model="form.method" class="input mt-1" data-testid="knx-ga-health-method-select">
            <option v-for="option in methodOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
          </select>
        </label>
        <label v-if="form.method === 'ga_passive'" class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.form.passiveWindow') }}
          <input v-model.number="form.passive_window_s" type="number" min="60" class="input mt-1" data-testid="knx-ga-health-window" />
          <span class="mt-1 block">{{ t('knxHealth.form.passiveWindowHint') }}</span>
        </label>
        <label class="text-xs text-slate-500 dark:text-slate-400 sm:col-span-2">{{ t('knxHealth.form.expectedSource') }}
          <input v-model="form.expected_source" class="input mt-1 font-mono" :placeholder="t('knxHealth.form.expectedSourcePlaceholder')" data-testid="knx-ga-health-expected" />
          <span class="mt-1 block">{{ t('knxHealth.form.expectedSourceHint') }}</span>
        </label>
        <!-- Only a periodic read uses the interval: a passive watch is evaluated once per window and sends nothing, so it has no timeout either. -->
        <label v-if="form.enabled && form.method === 'ga_read'" class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.form.interval') }}
          <input v-model.number="form.interval_s" type="number" min="60" class="input mt-1" data-testid="knx-ga-health-interval" />
        </label>
        <label v-if="form.method === 'ga_read'" class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.form.timeout') }}
          <input v-model.number="form.timeout_s" type="number" min="1" max="30" step="0.5" class="input mt-1" data-testid="knx-ga-health-timeout" />
        </label>
        <label class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.form.failThreshold') }}
          <input v-model.number="form.fail_threshold" type="number" min="1" max="20" class="input mt-1" />
        </label>
        <label class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.form.recoverThreshold') }}
          <input v-model.number="form.recover_threshold" type="number" min="1" max="20" class="input mt-1" />
        </label>
        <label class="text-xs text-slate-500 dark:text-slate-400 sm:col-span-2">{{ t('knxHealth.form.instance') }}
          <select v-model="form.adapter_instance_id" class="input mt-1" data-testid="knx-ga-health-instance">
            <option :value="null">{{ t('knxHealth.form.instanceAuto') }}</option>
            <option v-for="instance in instances" :key="instance.adapter_instance_id" :value="instance.adapter_instance_id">{{ instance.name }}</option>
          </select>
        </label>
      </div>
      <p class="text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.ga.busLoadHint') }}</p>
      <div v-if="saveError" class="text-xs text-red-600 dark:text-red-300" data-testid="knx-ga-health-save-error">{{ saveError }}</div>
      <div class="flex flex-wrap justify-end gap-2">
        <button v-if="monitored" type="button" class="btn-danger btn-sm" data-testid="knx-ga-health-remove" :disabled="saving" @click="save({ group_address: health.group_address })">
          {{ t('knxHealth.form.remove') }}
        </button>
        <button type="button" class="btn-secondary btn-sm" data-testid="knx-ga-health-cancel" @click="editing = false">{{ t('common.cancel') }}</button>
        <button class="btn-primary btn-sm" data-testid="knx-ga-health-save" :disabled="saving">{{ saving ? t('common.saving') : t('common.save') }}</button>
      </div>
    </form>
  </div>
</template>

<script setup>
// Health of one KNX group address (#1474): a function, not a device — any
// device may answer a read or send on it, so a sender is only an expectation.
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { knxHealthApi } from '@/api/client'
import Badge from '@/components/ui/Badge.vue'
import { useTz } from '@/composables/useTz'
import { activeStateVariant, causeKey, gaStateKey, methodKey } from '@/utils/knxHealth'

const props = defineProps({
  // GroupAddressHealthOut of the API
  health: { type: Object, required: true },
  instances: { type: Array, default: () => [] },
})
const emit = defineEmits(['changed'])

const { t } = useI18n()
const { fmtDateTime } = useTz()

const editing = ref(false)
const checking = ref(false)
const checkResult = ref(null)
const saving = ref(false)
const saveError = ref('')
const form = reactive({})

const monitored = computed(() => props.health.monitoring.method !== 'none')
const stateVariant = computed(() => (monitored.value || props.health.check.state !== 'unknown' ? activeStateVariant(props.health.check.state) : 'default'))
const stateLabel = computed(() =>
  monitored.value || props.health.check.state !== 'unknown' ? t(gaStateKey(props.health.check.state)) : t('knxHealth.ga.notMonitored'),
)
// On/off is the checkbox; the method only chooses how. Removing it is its own button.
const methodOptions = computed(() => ['ga_passive', 'ga_read'].map((value) => ({ value, label: t(methodKey(value)) })))

function toggleEditing() {
  if (!editing.value) {
    // Not monitored yet: offer the bus-friendly passive watch first.
    const monitoring = props.health.monitoring
    Object.assign(form, monitoring, {
      method: monitored.value ? monitoring.method : 'ga_passive',
      enabled: monitored.value ? monitoring.enabled : true,
      passive_window_s: monitoring.passive_window_s ?? 3600,
      expected_source: monitoring.expected_source ?? '',
    })
    saveError.value = ''
  }
  editing.value = !editing.value
}

function monitoringPayload() {
  return {
    ...form,
    group_address: props.health.group_address,
    expected_source: String(form.expected_source || '').trim() || null,
    passive_window_s: form.method === 'ga_passive' ? form.passive_window_s || null : null,
  }
}

async function save(payload) {
  saving.value = true
  saveError.value = ''
  try {
    await knxHealthApi.setGaMonitoring(payload)
    editing.value = false
    emit('changed', props.health.group_address)
  } catch (err) {
    const detail = err.response?.data?.detail
    saveError.value = typeof detail === 'string' ? detail : t('knxHealth.form.saveError')
  } finally {
    saving.value = false
  }
}

async function checkNow() {
  checking.value = true
  checkResult.value = null
  try {
    const { data } = await knxHealthApi.checkGa(props.health.group_address)
    checkResult.value = data.outcome
    emit('changed', props.health.group_address)
  } catch {
    checkResult.value = { code: 'requestFailed', params: {} }
  } finally {
    checking.value = false
  }
}
</script>
