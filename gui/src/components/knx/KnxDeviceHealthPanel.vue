<template>
  <section class="mt-5 border-t border-slate-200 pt-4 dark:border-slate-700" data-testid="knx-health-panel">
    <div class="flex items-center justify-between gap-2">
      <h4 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.panel.title') }}</h4>
      <HelpButton help-id="knxdevices-health" />
    </div>

    <div v-if="loading && !health" class="mt-2 text-sm text-slate-500" data-testid="knx-health-loading">{{ t('common.loading') }}</div>
    <div v-else-if="loadError" class="mt-2 text-sm text-slate-500" data-testid="knx-health-unavailable">{{ loadError }}</div>
    <template v-else-if="health">
      <dl class="mt-3 grid grid-cols-[9rem_1fr] gap-x-3 gap-y-2 text-sm">
        <dt class="text-slate-500">{{ t('knxHealth.panel.passive') }}</dt>
        <dd>
          <Badge :variant="passiveStateVariant(health.passive_state)" data-testid="knx-health-passive-state">
            {{ t(passiveStateKey(health.passive_state)) }}
          </Badge>
        </dd>
        <dt class="text-slate-500">{{ t('knxHealth.panel.lastSeen') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100" data-testid="knx-health-last-seen">{{ fmtDateTime(health.last_seen_at) }}</dd>
        <template v-if="lastObservation">
          <dt class="text-slate-500">{{ t('knxHealth.panel.lastTelegram') }}</dt>
          <dd class="text-slate-800 dark:text-slate-100" data-testid="knx-health-last-telegram">
            <span class="font-mono">{{ lastObservation.last_apci || '—' }}</span>
            <span v-if="lastObservation.last_group_address" class="ml-1 font-mono">→ {{ formatGa(lastObservation.last_group_address, knxProject.groupAddressStyle) }}</span>
            <span v-else-if="lastObservation.last_destination_individual" class="ml-1 font-mono">→ {{ lastObservation.last_destination_individual }}</span>
            <span v-if="lastObservation.last_data_secure" class="ml-1"><Badge variant="info" size="xs">{{ t('knxHealth.panel.secure') }}</Badge></span>
            <span v-if="lastObservation.last_repeated" class="ml-1"><Badge variant="warning" size="xs">{{ t('knxHealth.panel.repeated') }}</Badge></span>
          </dd>
          <dt class="text-slate-500">{{ t('knxHealth.panel.instance') }}</dt>
          <dd class="text-slate-800 dark:text-slate-100">{{ lastObservation.adapter_instance_name || lastObservation.adapter_instance_id }}</dd>
        </template>
      </dl>
      <p class="mt-2 text-xs text-slate-500">{{ t('knxHealth.panel.staleHint', { hours: staleHours }) }}</p>

      <dl class="mt-4 grid grid-cols-[9rem_1fr] gap-x-3 gap-y-2 text-sm">
        <dt class="text-slate-500">{{ t('knxHealth.panel.active') }}</dt>
        <dd class="flex flex-wrap items-center gap-1">
          <Badge :variant="activeStateVariant(health.check.state)" data-testid="knx-health-active-state">{{ t(activeStateKey(health.check.state)) }}</Badge>
          <Badge v-if="health.check.alarm_active" variant="danger" size="xs" data-testid="knx-health-alarm">{{ t('knxHealth.panel.alarm') }}</Badge>
        </dd>
        <dt class="text-slate-500">{{ t('knxHealth.panel.method') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100">{{ t(methodKey(health.monitoring.enabled ? health.monitoring.method : 'none')) }}</dd>
        <dt class="text-slate-500">{{ t('knxHealth.panel.lastChecked') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100">{{ fmtDateTime(health.check.last_checked_at) }}</dd>
        <dt class="text-slate-500">{{ t('knxHealth.panel.lastSuccess') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100">{{ fmtDateTime(health.check.last_success_at) }}</dd>
        <dt class="text-slate-500">{{ t('knxHealth.panel.responseTime') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100">{{ health.check.response_ms != null ? t('knxHealth.panel.ms', { ms: health.check.response_ms }) : '—' }}</dd>
        <dt class="text-slate-500">{{ t('knxHealth.panel.series') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100">{{ t('knxHealth.panel.seriesValue', { ok: health.check.consecutive_ok, fail: health.check.consecutive_fail }) }}</dd>
        <template v-if="health.check.last_error_code">
          <dt class="text-slate-500">{{ t('knxHealth.panel.cause') }}</dt>
          <dd class="text-slate-800 dark:text-slate-100" data-testid="knx-health-cause">{{ t(causeKey(health.check.last_error_code), health.check.last_error_params || {}) }}</dd>
        </template>
        <dt class="text-slate-500">{{ t('knxHealth.panel.nextCheck') }}</dt>
        <dd class="text-slate-800 dark:text-slate-100">{{ fmtDateTime(health.check.next_check_at) }}</dd>
      </dl>

      <div v-if="canEdit" class="mt-3 flex flex-wrap items-center gap-2">
        <button class="btn-secondary btn-sm" data-testid="knx-health-check-now" :disabled="checking" @click="checkNow">
          {{ checking ? t('knxHealth.panel.checking') : t('knxHealth.panel.checkNow') }}
        </button>
        <span v-if="checkResult" class="text-xs text-slate-600 dark:text-slate-300" data-testid="knx-health-check-result">
          {{ t(causeKey(checkResult.code), checkResult.params || {}) }}
        </span>
      </div>

      <form v-if="canEdit" class="mt-4 flex flex-col gap-2 rounded-lg border border-slate-200 p-3 dark:border-slate-700" data-testid="knx-health-monitoring-form" @submit.prevent="saveMonitoring">
        <div class="text-xs font-semibold text-slate-500">{{ t('knxHealth.form.title') }}</div>
        <label class="flex items-center gap-2 text-sm">
          <input v-model="form.enabled" type="checkbox" data-testid="knx-health-enabled" />
          {{ t('knxHealth.form.enabled') }}
        </label>
        <label class="text-xs text-slate-500">{{ t('knxHealth.form.method') }}
          <select v-model="form.method" class="input mt-1" data-testid="knx-health-method">
            <option v-for="option in methodOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
          </select>
        </label>
        <label v-if="needsGroupAddress" class="text-xs text-slate-500">{{ t('knxHealth.form.groupAddress') }}
          <input v-model="form.group_address" class="input mt-1 font-mono" data-testid="knx-health-group-address" />
        </label>
        <label v-if="form.method === 'ga_passive'" class="text-xs text-slate-500">{{ t('knxHealth.form.passiveWindow') }}
          <input v-model.number="form.passive_window_s" type="number" min="60" class="input mt-1" data-testid="knx-health-passive-window" />
        </label>
        <div class="grid grid-cols-2 gap-2">
          <label class="text-xs text-slate-500">{{ t('knxHealth.form.interval') }}
            <input v-model.number="form.interval_s" type="number" min="60" class="input mt-1" data-testid="knx-health-interval" />
          </label>
          <label class="text-xs text-slate-500">{{ t('knxHealth.form.timeout') }}
            <input v-model.number="form.timeout_s" type="number" min="1" max="30" step="0.5" class="input mt-1" />
          </label>
          <label class="text-xs text-slate-500">{{ t('knxHealth.form.failThreshold') }}
            <input v-model.number="form.fail_threshold" type="number" min="1" max="20" class="input mt-1" />
          </label>
          <label class="text-xs text-slate-500">{{ t('knxHealth.form.recoverThreshold') }}
            <input v-model.number="form.recover_threshold" type="number" min="1" max="20" class="input mt-1" />
          </label>
        </div>
        <label class="text-xs text-slate-500">{{ t('knxHealth.form.staleAfter') }}
          <input v-model.number="form.stale_after_s" type="number" min="60" class="input mt-1" :placeholder="t('knxHealth.form.staleAfterDefault')" />
        </label>
        <label class="text-xs text-slate-500">{{ t('knxHealth.form.instance') }}
          <select v-model="form.adapter_instance_id" class="input mt-1" data-testid="knx-health-instance">
            <option :value="null">{{ t('knxHealth.form.instanceAuto') }}</option>
            <option v-for="instance in instances" :key="instance.adapter_instance_id" :value="instance.adapter_instance_id">{{ instance.name }}</option>
          </select>
        </label>
        <p class="text-xs text-slate-500">{{ t('knxHealth.form.busLoadHint') }}</p>
        <div v-if="saveError" class="text-xs text-red-600 dark:text-red-300" data-testid="knx-health-save-error">{{ saveError }}</div>
        <div class="flex justify-end">
          <button class="btn-primary btn-sm" data-testid="knx-health-save" :disabled="saving">{{ saving ? t('common.saving') : t('common.save') }}</button>
        </div>
      </form>

      <div class="mt-4">
        <div class="text-xs font-semibold text-slate-500">{{ t('knxHealth.panel.events') }}</div>
        <div v-if="!health.events?.length" class="mt-1 text-xs text-slate-500">{{ t('knxHealth.panel.noEvents') }}</div>
        <ul v-else class="mt-1 flex flex-col gap-1">
          <li v-for="event in health.events.slice(0, 10)" :key="event.id" class="text-xs text-slate-600 dark:text-slate-300" data-testid="knx-health-event">
            <span class="text-slate-500">{{ fmtDateTime(event.ts) }}</span>
            <Badge :variant="eventVariant(event.severity)" size="xs" class="ml-1">{{ t(eventKey(event.kind), event.params || {}) }}</Badge>
          </li>
        </ul>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { knxHealthApi } from '@/api/client'
import Badge from '@/components/ui/Badge.vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import { useTz } from '@/composables/useTz'
import { useKnxProjectStore } from '@/stores/knxProject'
import { formatGa } from '@/utils/groupAddress'
import {
  activeStateKey,
  activeStateVariant,
  causeKey,
  eventKey,
  eventVariant,
  methodKey,
  passiveStateKey,
  passiveStateVariant,
} from '@/utils/knxHealth'

const props = defineProps({
  pa: { type: String, required: true },
  canEdit: { type: Boolean, default: false },
})
const emit = defineEmits(['updated'])

const { t } = useI18n()
const { fmtDateTime } = useTz()
const knxProject = useKnxProjectStore()

const health = ref(null)
const loading = ref(false)
const loadError = ref('')
const checking = ref(false)
const checkResult = ref(null)
const saving = ref(false)
const saveError = ref('')
const instances = ref([])
const form = reactive(emptyForm())
let requestToken = 0

const lastObservation = computed(() => health.value?.observations?.[0] ?? null)
const staleHours = computed(() => Math.round(((health.value?.stale_after_s ?? 86400) / 3600) * 10) / 10)
const needsGroupAddress = computed(() => form.method === 'ga_read' || form.method === 'ga_passive')
const methodOptions = computed(() => ['none', 'pa_check', 'ga_read', 'ga_passive'].map((value) => ({ value, label: t(methodKey(value)) })))

function emptyForm() {
  return {
    method: 'none',
    enabled: false,
    adapter_instance_id: null,
    interval_s: 3600,
    timeout_s: 3,
    fail_threshold: 3,
    recover_threshold: 2,
    group_address: '',
    passive_window_s: null,
    stale_after_s: null,
  }
}

// The API always returns a monitoring configuration (defaults when none is stored).
function fillForm(monitoring) {
  Object.assign(form, emptyForm(), monitoring)
  // Shown in the project's notation, saved back in any notation (#1296).
  form.group_address = monitoring.group_address ? formatGa(monitoring.group_address, knxProject.groupAddressStyle) : ''
}

async function load() {
  const token = ++requestToken
  loading.value = true
  loadError.value = ''
  checkResult.value = null
  try {
    const { data } = await knxHealthApi.getDevice(props.pa)
    if (token !== requestToken) return
    health.value = data
    fillForm(data.monitoring)
  } catch (err) {
    if (token !== requestToken) return
    health.value = null
    loadError.value = t('knxHealth.panel.unavailable')
  } finally {
    if (token === requestToken) loading.value = false
  }
}

async function loadInstances() {
  try {
    const { data } = await knxHealthApi.instances()
    instances.value = data ?? []
  } catch {
    instances.value = []
  }
}

async function checkNow() {
  checking.value = true
  checkResult.value = null
  try {
    const { data } = await knxHealthApi.check(props.pa)
    checkResult.value = data.outcome
    if (health.value) health.value = { ...health.value, check: data.check }
    emit('updated', props.pa)
  } catch (err) {
    checkResult.value = { code: 'requestFailed', params: {} }
  } finally {
    checking.value = false
  }
}

function monitoringPayload() {
  const payload = { ...form }
  payload.group_address = needsGroupAddress.value ? String(form.group_address || '').trim() || null : null
  payload.passive_window_s = form.method === 'ga_passive' ? form.passive_window_s || null : null
  payload.stale_after_s = form.stale_after_s || null
  return payload
}

async function saveMonitoring() {
  saving.value = true
  saveError.value = ''
  try {
    const { data } = await knxHealthApi.setMonitoring(props.pa, monitoringPayload())
    fillForm(data)
    await load()
    emit('updated', props.pa)
  } catch (err) {
    const detail = err.response?.data?.detail
    saveError.value = typeof detail === 'string' ? detail : t('knxHealth.form.saveError')
  } finally {
    saving.value = false
  }
}

watch(
  () => props.pa,
  () => {
    health.value = null
    load()
  },
  { immediate: true },
)
watch(
  () => props.canEdit,
  (canEdit) => {
    if (canEdit) loadInstances()
  },
  { immediate: true },
)
</script>
