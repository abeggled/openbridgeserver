<template>
  <div class="flex flex-col gap-5">
    <div class="flex flex-wrap items-center gap-3">
      <div class="flex-1 min-w-64">
        <h2 class="text-xl font-bold text-slate-800 dark:text-slate-100">{{ t('knxHealth.view.title') }}</h2>
        <p class="text-sm text-slate-500 dark:text-slate-400 mt-0.5">{{ t('knxHealth.view.subtitle') }}</p>
      </div>
      <button class="btn-secondary" data-testid="knx-diag-refresh" :disabled="loading" @click="refresh">{{ t('knxDevices.reload') }}</button>
    </div>

    <div v-if="error" class="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-600 dark:text-red-300" data-testid="knx-diag-error">{{ error }}</div>

    <div v-if="!loading && !instances.length && !error" class="card p-6 text-sm text-slate-500 dark:text-slate-400" data-testid="knx-diag-empty">
      {{ t('knxHealth.view.noInstances') }}
    </div>

    <div v-if="instances.length > 1" class="flex flex-wrap gap-2" data-testid="knx-diag-instances">
      <button
        v-for="instance in instances"
        :key="instance.adapter_instance_id"
        :class="instance.adapter_instance_id === selectedId ? 'btn-primary' : 'btn-secondary'"
        :data-testid="`knx-diag-instance-${instance.adapter_instance_id}`"
        @click="selectInstance(instance.adapter_instance_id)"
      >
        {{ instance.name }}
      </button>
    </div>

    <!-- #1296: group addresses below (monitoring, talkers, events) fall back to three-level notation -->
    <GaStyleNotice />

    <template v-if="selected">
      <div class="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
        <section class="card p-4" data-testid="knx-diag-capabilities">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.capabilities') }}</h3>
            <HelpButton help-id="knxdiagnostics-capabilities" />
          </div>
          <div class="mt-2 flex flex-wrap items-center gap-2 text-sm">
            <span class="text-slate-500 dark:text-slate-400">{{ t('knxHealth.view.depth') }}</span>
            <Badge variant="info" data-testid="knx-diag-depth">{{ t(depthKey(selected.diagnosis_depth)) }}</Badge>
            <span class="text-slate-500 dark:text-slate-400">{{ t('knxHealth.view.connectionType') }}</span>
            <span class="font-mono text-slate-700 dark:text-slate-200">{{ selected.connection_type }}</span>
            <Badge :variant="selected.connected ? 'success' : 'default'" size="xs">
              {{ selected.connected ? t('knxHealth.view.connected') : selected.running ? t('knxHealth.view.disconnected') : t('knxHealth.view.notRunning') }}
            </Badge>
          </div>
          <div v-if="selected.startup_gate_until" class="mt-2 text-xs text-slate-500 dark:text-slate-400" data-testid="knx-diag-startup-gate">
            {{ t('knxHealth.view.startupGate', { time: fmtDateTime(selected.startup_gate_until) }) }}
          </div>
          <div v-if="selected.bus_state?.repeat_flag_implausible" class="mt-2 rounded bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300" data-testid="knx-diag-repeat-implausible">
            {{ t('knxHealth.view.repeatImplausible') }}
          </div>
          <table class="mt-3 w-full text-sm">
            <tbody>
              <tr v-for="row in capabilityRows" :key="row.key" class="border-t border-slate-100 dark:border-slate-700">
                <td class="py-1 pr-2 text-slate-600 dark:text-slate-300">{{ t(capabilityKey(row.key)) }}</td>
                <td class="py-1 text-right">
                  <Badge :variant="availabilityVariant(row.availability)" size="xs" :data-testid="`knx-diag-cap-${row.key}`">{{ t(availabilityKey(row.availability)) }}</Badge>
                </td>
              </tr>
            </tbody>
          </table>
          <p class="mt-2 text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.view.notLabVerified') }}</p>
          <p class="mt-1 text-xs text-slate-500 dark:text-slate-400" data-testid="knx-diag-evidence">
            {{ t('knxHealth.view.evidence', { frames: selected.evidence.frames ?? 0, repeated: selected.evidence.repeated_frames ?? 0, confirmations: selected.evidence.confirmations ?? 0 }) }}
          </p>
        </section>

        <section class="card p-4" data-testid="knx-diag-rates">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.rates') }}</h3>
            <HelpButton help-id="knxdiagnostics-bus" />
          </div>
          <div class="mt-2 flex flex-wrap gap-2">
            <Badge v-if="selected.bus_state?.repeat_ratio_high" variant="warning" data-testid="knx-diag-alarm-repeat">{{ t('knxHealth.view.alarmRepeat') }}</Badge>
            <Badge v-if="selected.bus_state?.confirmation_errors_high" variant="warning" data-testid="knx-diag-alarm-confirmation">{{ t('knxHealth.view.alarmConfirmation') }}</Badge>
          </div>
          <table class="mt-2 w-full text-sm">
            <thead class="text-xs text-slate-500 dark:text-slate-400">
              <tr><th class="text-left font-normal" /><th class="text-right font-normal">{{ t('knxHealth.view.window1m') }}</th><th class="text-right font-normal">{{ t('knxHealth.view.window5m') }}</th></tr>
            </thead>
            <tbody>
              <tr v-for="row in rateRows" :key="row.key" class="border-t border-slate-100 dark:border-slate-700" :data-testid="`knx-diag-rate-${row.key}`">
                <td class="py-1 text-slate-600 dark:text-slate-300">{{ t(`knxHealth.rate.${row.key}`) }}</td>
                <td class="py-1 text-right font-mono">{{ row.available ? row.short : t('knxHealth.view.notAvailable') }}</td>
                <td class="py-1 text-right font-mono">{{ row.available ? row.long : t('knxHealth.view.notAvailable') }}</td>
              </tr>
            </tbody>
          </table>
          <p class="mt-2 text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.view.noBusLoad') }}</p>
          <div class="mt-2 grid grid-cols-2 gap-2 text-xs text-slate-500 dark:text-slate-400">
            <div data-testid="knx-diag-hops">{{ t('knxHealth.view.hopCounts') }}: <span class="font-mono">{{ distributionText(selected.summary_5m.hop_counts) }}</span></div>
            <div>{{ t('knxHealth.view.priorities') }}: <span class="font-mono">{{ distributionText(selected.summary_5m.priorities) }}</span></div>
          </div>
        </section>
      </div>

      <section class="card p-4" data-testid="knx-diag-trend-card">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.trend') }}</h3>
          <div class="flex items-center gap-2">
            <select v-model.number="historyMinutes" class="input" data-testid="knx-diag-history-range" @change="loadHistory">
              <option v-for="option in historyOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
            <HelpButton help-id="knxdiagnostics-trend" />
          </div>
        </div>
        <KnxBusTrendChart class="mt-3" :buckets="history" />
      </section>

      <section class="card p-4" data-testid="knx-diag-talkers">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.talkers') }}</h3>
          <HelpButton help-id="knxdiagnostics-talkers" />
        </div>
        <p class="mt-1 text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.view.senderNotCause') }}</p>
        <div class="mt-3 grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div v-for="table in talkerTables" :key="table.key">
            <div class="text-xs font-semibold text-slate-500 dark:text-slate-400">{{ t(`knxHealth.talkers.${table.key}`) }}</div>
            <div v-if="!table.rows.length" class="mt-1 text-xs text-slate-500 dark:text-slate-400">{{ t('knxHealth.talkers.none') }}</div>
            <table v-else class="mt-1 w-full text-xs" :data-testid="`knx-diag-talkers-${table.key}`">
              <tbody>
                <tr v-for="row in table.rows" :key="`${row.source}>${row.destination}`" class="border-t border-slate-100 dark:border-slate-700">
                  <td class="py-0.5 font-mono">{{ row.source }}<span v-if="row.destinationText"> → {{ row.destinationText }}</span></td>
                  <td class="py-0.5 text-right font-mono">{{ table.key === 'frames' ? row.frames : row.repeated }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section class="card p-4" data-testid="knx-diag-group-addresses">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.ga.title') }}</h3>
          <HelpButton help-id="knxdiagnostics-groupaddresses" />
        </div>
        <div v-if="!groupAddresses.length" class="mt-2 text-sm text-slate-500 dark:text-slate-400" data-testid="knx-diag-ga-empty">{{ t('knxHealth.ga.none') }}</div>
        <ul v-else class="mt-2 flex flex-col">
          <li
            v-for="item in groupAddresses"
            :key="item.group_address"
            class="flex flex-col gap-1 border-t border-slate-100 py-2 dark:border-slate-700"
            :data-testid="`knx-diag-ga-${item.group_address}`"
          >
            <div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-sm">
              <span class="font-mono text-slate-800 dark:text-slate-100">{{ formatGa(item.group_address, knxProject.groupAddressStyle) }}</span>
              <span v-if="item.name" class="text-slate-700 dark:text-slate-200">{{ item.name }}</span>
              <RouterLink
                v-for="datapoint in item.datapoints"
                :key="datapoint.id"
                :to="{ name: 'DataPointDetail', params: { id: datapoint.id } }"
                class="text-xs text-blue-600 hover:underline dark:text-blue-300"
                data-testid="knx-diag-ga-datapoint"
              >{{ datapoint.name }}</RouterLink>
            </div>
            <KnxGroupAddressHealth :health="item" :instances="instances" @changed="loadGroupAddresses" />
          </li>
        </ul>
      </section>

      <div class="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
        <section class="card p-4" data-testid="knx-diag-unknown">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.unknownSources') }}</h3>
            <HelpButton help-id="knxdiagnostics-unknown" />
          </div>
          <div v-if="!unknownSources.length" class="mt-2 text-sm text-slate-500 dark:text-slate-400">{{ t('knxHealth.view.noUnknownSources') }}</div>
          <table v-else class="mt-2 w-full text-sm">
            <tbody>
              <tr v-for="source in unknownSources" :key="source.individual_address" class="border-t border-slate-100 dark:border-slate-700" :data-testid="`knx-diag-unknown-${source.individual_address}`">
                <td class="py-1 font-mono">{{ source.individual_address }}</td>
                <td class="py-1 text-xs text-slate-500 dark:text-slate-400">{{ fmtDateTime(source.last_seen_at) }}</td>
                <td class="py-1 text-right text-xs font-mono text-slate-500 dark:text-slate-400">{{ source.observations[0]?.last_apci }}</td>
              </tr>
            </tbody>
          </table>
        </section>

        <section class="card p-4" data-testid="knx-diag-events">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.events') }}</h3>
            <HelpButton help-id="knxdiagnostics-events" />
          </div>
          <div v-if="!events.length" class="mt-2 text-sm text-slate-500 dark:text-slate-400">{{ t('knxHealth.panel.noEvents') }}</div>
          <ul v-else class="mt-2 flex flex-col gap-1 text-xs">
            <li v-for="event in events" :key="event.id" class="flex flex-wrap items-center gap-2" data-testid="knx-diag-event">
              <span class="text-slate-500 dark:text-slate-400">{{ fmtDateTime(event.ts) }}</span>
              <Badge :variant="eventVariant(event.severity)" size="xs">{{ t(eventKey(event.kind), eventParams(event)) }}</Badge>
              <span v-if="event.individual_address" class="font-mono text-slate-500 dark:text-slate-400">{{ event.individual_address }}</span>
              <span v-if="event.group_address" class="font-mono text-slate-500 dark:text-slate-400">{{ formatGa(event.group_address, knxProject.groupAddressStyle) }}</span>
            </li>
          </ul>
        </section>
      </div>

      <section class="card p-4" data-testid="knx-diag-settings">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ t('knxHealth.view.settings') }}</h3>
          <HelpButton help-id="knxdiagnostics-settings" />
        </div>
        <form class="mt-3 grid grid-cols-1 md:grid-cols-3 gap-3" @submit.prevent="saveSettings">
          <label class="flex items-center gap-2 text-sm md:col-span-3">
            <input v-model="settingsForm.maintenance" type="checkbox" data-testid="knx-diag-maintenance" />
            {{ t('knxHealth.settings.maintenance') }}
          </label>
          <label v-for="field in settingsFields" :key="field.key" class="text-xs text-slate-500 dark:text-slate-400">
            {{ t(`knxHealth.settings.${field.key}`) }}
            <input v-model.number="settingsForm[field.key]" type="number" :min="field.min" :max="field.max" :step="field.step || 1" class="input mt-1" :data-testid="`knx-diag-setting-${field.key}`" />
          </label>
          <div v-if="settingsError" class="text-xs text-red-600 dark:text-red-300 md:col-span-3" data-testid="knx-diag-settings-error">{{ settingsError }}</div>
          <div class="md:col-span-3 flex justify-end">
            <button class="btn-primary" data-testid="knx-diag-settings-save" :disabled="settingsSaving">{{ settingsSaving ? t('common.saving') : t('common.save') }}</button>
          </div>
        </form>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { knxHealthApi } from '@/api/client'
import KnxBusTrendChart from '@/components/knx/KnxBusTrendChart.vue'
import KnxGroupAddressHealth from '@/components/knx/KnxGroupAddressHealth.vue'
import Badge from '@/components/ui/Badge.vue'
import GaStyleNotice from '@/components/ui/GaStyleNotice.vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import { useTz } from '@/composables/useTz'
import { useKnxProjectStore } from '@/stores/knxProject'
import { formatGa } from '@/utils/groupAddress'
import {
  availabilityKey,
  availabilityVariant,
  capabilityKey,
  depthKey,
  eventKey,
  eventVariant,
  ratioPercent,
  translatedEventParams,
} from '@/utils/knxHealth'

const REFRESH_MS = 10000
const { t } = useI18n()
const { fmtDateTime } = useTz()
const knxProject = useKnxProjectStore()

const instances = ref([])
const selectedId = ref(null)
const history = ref([])
const historyMinutes = ref(60)
const unknownSources = ref([])
const groupAddresses = ref([])
const events = ref([])
const loading = ref(false)
const error = ref('')
const settingsForm = reactive({})
const settingsSaving = ref(false)
const settingsError = ref('')
let timer = null

const selected = computed(() => instances.value.find((instance) => instance.adapter_instance_id === selectedId.value) ?? null)
const historyOptions = computed(() => [
  { value: 60, label: t('knxHealth.view.range1h') },
  { value: 360, label: t('knxHealth.view.range6h') },
  { value: 1440, label: t('knxHealth.view.range24h') },
])
const settingsFields = [
  { key: 'max_checks_per_minute', min: 1, max: 60 },
  { key: 'startup_delay_s', min: 0, max: 3600 },
  { key: 'passive_stale_after_s', min: 60, max: 604800 },
  { key: 'repeat_ratio_threshold', min: 0.01, max: 1, step: 0.01 },
  { key: 'repeat_min_frames', min: 1, max: 100000 },
  { key: 'confirmation_error_threshold', min: 1, max: 100000 },
]

// The computeds below are only rendered inside `v-if="selected"`.
const capabilityRows = computed(() =>
  Object.entries(selected.value.capabilities ?? {}).map(([key, cell]) => ({ key, availability: cell.availability })),
)

const rateRows = computed(() => {
  const instance = selected.value
  const short = instance.summary_1m
  const long = instance.summary_5m
  const available = (key) => instance.capabilities?.[key]?.availability !== 'unavailable'
  const percent = (summary) => {
    const value = ratioPercent(summary.repeat_ratio)
    return value === null ? '—' : `${value} %`
  }
  return [
    { key: 'framesPerS', short: short.frames_per_s, long: long.frames_per_s, available: true },
    { key: 'logicalPerS', short: short.logical_per_s, long: long.logical_per_s, available: true },
    { key: 'frames', short: short.frames_in, long: long.frames_in, available: true },
    { key: 'repeated', short: short.repeated_in, long: long.repeated_in, available: true },
    { key: 'repeatRatio', short: percent(short), long: percent(long), available: true },
    { key: 'framesOut', short: short.frames_out, long: long.frames_out, available: true },
    { key: 'diagnosticOut', short: short.diagnostic_out, long: long.diagnostic_out, available: true },
    { key: 'confirmationErrors', short: short.confirmation_errors, long: long.confirmation_errors, available: available('confirmations') },
    { key: 'confirmationTimeouts', short: short.confirmation_timeouts, long: long.confirmation_timeouts, available: available('confirmation_timeouts') },
    { key: 'parseErrors', short: short.parse_errors + short.unsupported_frames, long: long.parse_errors + long.unsupported_frames, available: true },
    { key: 'secureUndecodable', short: short.secure_undecodable, long: long.secure_undecodable, available: true },
    { key: 'connectionLosses', short: short.connection_losses, long: long.connection_losses, available: true },
  ]
})

function talkerRows(rows) {
  return (rows ?? []).map((row) => ({ ...row, destinationText: row.destination ? formatGa(row.destination, knxProject.groupAddressStyle) : '' }))
}

const talkerTables = computed(() => {
  const summary = selected.value.summary_5m
  return [
    { key: 'frames', rows: talkerRows(summary.top_sources_frames) },
    { key: 'repeatedSources', rows: talkerRows(summary.top_sources_repeated) },
    { key: 'repeatedPairs', rows: talkerRows(summary.top_pairs_repeated) },
  ]
})

function distributionText(distribution) {
  const entries = Object.entries(distribution ?? {})
  return entries.length ? entries.map(([key, value]) => `${key}:${value}`).join(' ') : '—'
}

function eventParams(event) {
  const params = translatedEventParams(event, t)
  if (params.ratio !== undefined) params.percent = ratioPercent(params.ratio)
  if (params.destination) params.destination = formatGa(params.destination, knxProject.groupAddressStyle)
  return params
}

function fillSettings(settings) {
  Object.keys(settingsForm).forEach((key) => delete settingsForm[key])
  Object.assign(settingsForm, settings || {})
}

// Latest request wins: a late response for a previously selected instance, range or
// refresh must not overwrite what a newer request shows.
let instancesRequest = 0
let historyRequest = 0
let sideDataRequest = 0
let groupAddressRequest = 0

async function loadInstances() {
  // A refresh still pending from before a save would otherwise bring back the old settings.
  const request = ++instancesRequest
  const { data } = await knxHealthApi.instances()
  if (request !== instancesRequest) return
  instances.value = data ?? []
  if (!instances.value.some((instance) => instance.adapter_instance_id === selectedId.value)) {
    selectedId.value = instances.value[0]?.adapter_instance_id ?? null
    fillSettings(selected.value?.settings)
  }
}

async function loadHistory() {
  const request = ++historyRequest
  if (!selectedId.value) {
    history.value = []
    return
  }
  const { data } = await knxHealthApi.history(selectedId.value, historyMinutes.value)
  if (request === historyRequest) history.value = data.buckets ?? []
}

async function loadGroupAddresses() {
  // Own counter: the reload after a monitoring change runs outside a refresh.
  const request = ++groupAddressRequest
  const { data } = await knxHealthApi.groupAddresses()
  if (request === groupAddressRequest) groupAddresses.value = data ?? []
}

async function loadSideData() {
  const request = ++sideDataRequest
  const [unknown, eventList] = await Promise.all([
    knxHealthApi.unknownSources(),
    knxHealthApi.events(selectedId.value ? { instance_id: selectedId.value, limit: 100 } : { limit: 100 }),
    loadGroupAddresses(),
  ])
  if (request !== sideDataRequest) return
  unknownSources.value = unknown.data ?? []
  events.value = eventList.data ?? []
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    await loadInstances()
    await Promise.all([loadHistory(), loadSideData()])
  } catch (err) {
    error.value = typeof err.response?.data?.detail === 'string' ? err.response.data.detail : t('knxHealth.view.loadError')
  } finally {
    loading.value = false
  }
}

async function selectInstance(id) {
  selectedId.value = id
  fillSettings(selected.value?.settings)
  await refresh()
}

async function saveSettings() {
  settingsSaving.value = true
  settingsError.value = ''
  try {
    const instanceId = selectedId.value
    const { data } = await knxHealthApi.setSettings(instanceId, { ...settingsForm })
    // Another instance may have been selected meanwhile: its form must not get this instance's settings.
    if (selectedId.value === instanceId) fillSettings(data)
    await refresh()
  } catch (err) {
    settingsError.value = typeof err.response?.data?.detail === 'string' ? err.response.data.detail : t('knxHealth.settings.saveError')
  } finally {
    settingsSaving.value = false
  }
}

onMounted(() => {
  knxProject.load()
  refresh()
  timer = window.setInterval(refresh, REFRESH_MS)
})

onBeforeUnmount(() => {
  window.clearInterval(timer)
})
</script>

