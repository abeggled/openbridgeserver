<template>
  <div class="flex flex-col gap-5" v-if="dp">
    <!-- Breadcrumb + header -->
    <div>
      <RouterLink to="/datapoints" class="text-sm text-blue-400 hover:underline">{{ $t('datapoints.detail.backToList') }}</RouterLink>
      <div class="flex flex-wrap items-start gap-3 mt-2">
        <div class="flex-1">
          <h2 class="text-xl font-bold text-slate-800 dark:text-slate-100">{{ dp.name }}</h2>
          <p class="text-sm text-slate-500 font-mono mt-0.5">{{ dp.id }}</p>
        </div>
        <Badge v-if="dp.system" variant="muted" :title="$t('datapoints.systemReadOnly')" data-testid="dp-system-badge">{{ $t('datapoints.system') }}</Badge>
        <Badge variant="info">{{ dp.data_type }}</Badge>
        <Badge :variant="qualityVariant(liveState?.quality ?? dp.quality)" dot>
          {{ qualityLabel(liveState?.quality ?? dp.quality) ?? '—' }}
        </Badge>
      </div>
    </div>

    <div class="grid lg:grid-cols-3 gap-4">
      <!-- Current value card -->
      <div class="card p-5 flex flex-col gap-3">
        <div class="flex items-center justify-between">
          <div class="text-xs font-semibold text-slate-500 uppercase tracking-wide">{{ $t('datapoints.detail.currentValue') }}</div>
          <HelpButton help-id="datapoints-detail" />
        </div>
        <div class="text-4xl font-bold font-mono text-blue-600 dark:text-blue-300">
          {{ displayVal }}
        </div>
        <div class="text-xs text-slate-500">
          {{ liveState?.ts ? fmtDateTime(liveState.ts) : fmtDateTime(dp.updated_at) }}
        </div>
        <div class="font-mono text-xs text-slate-600 break-all">{{ dp.mqtt_topic }}</div>
        <div v-if="dp.mqtt_alias" class="font-mono text-xs text-slate-600 break-all">{{ dp.mqtt_alias }}</div>
        <div class="border-t border-slate-200 dark:border-slate-700 pt-4 mt-1">
          <div class="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-2">{{ $t('datapoints.detail.writeValue') }}</div>
          <div v-if="bindingsLoading" class="flex items-center py-1"><Spinner size="sm" /></div>
          <div v-else-if="dp.system" class="text-xs text-slate-500" data-testid="dp-system-readonly">
            {{ $t('datapoints.systemReadOnly') }}
          </div>
          <div v-else-if="canWriteValue" class="flex flex-wrap items-center gap-2">
            <template v-if="dp.data_type === 'BOOLEAN'">
              <button
                @click="writeDetailValue(true)"
                :disabled="writeBusy"
                class="btn-secondary btn-sm"
                :class="{ 'ring-2 ring-blue-400': currentRawValue === true }"
              >
                true
              </button>
              <button
                @click="writeDetailValue(false)"
                :disabled="writeBusy"
                class="btn-secondary btn-sm"
                :class="{ 'ring-2 ring-blue-400': currentRawValue === false }"
              >
                false
              </button>
            </template>
            <template v-else>
              <input
                v-model="writeDraft"
                type="text"
                class="input flex-1 min-w-36"
                @keyup.enter="writeDetailValue(writeDraft)"
              />
              <button @click="writeDetailValue(writeDraft)" :disabled="writeBusy" class="btn-primary btn-sm">
                {{ $t('datapoints.detail.write') }}
              </button>
            </template>
          </div>
          <div v-else class="text-xs text-slate-500">
            {{ $t('datapoints.detail.noWritableBinding') }}
          </div>
          <div v-if="writeFeedback" class="text-xs mt-2" :class="writeFeedback.type === 'error' ? 'text-red-500' : 'text-green-600'">
            {{ writeFeedback.text }}
          </div>
        </div>
      </div>

      <!-- Properties -->
      <div class="card p-5 col-span-2">
        <div class="flex items-center justify-between mb-4">
          <div class="text-xs font-semibold text-slate-500 uppercase tracking-wide">{{ $t('datapoints.detail.properties') }}</div>
          <HelpButton help-id="datapoints-detail-properties" />
        </div>
        <dl class="grid grid-cols-2 gap-x-4 gap-y-3 text-sm">
          <dt class="text-slate-500">{{ $t('datapoints.table.name') }}</dt>       <dd class="text-slate-700 dark:text-slate-200">{{ dp.name }}</dd>
          <dt class="text-slate-500">{{ $t('datapoints.detail.datatype') }}</dt>   <dd><Badge variant="info" size="xs">{{ dp.data_type }}</Badge></dd>
          <dt class="text-slate-500">{{ $t('datapoints.detail.unit') }}</dt>    <dd class="text-slate-700 dark:text-slate-200">{{ dp.unit ?? '—' }}</dd>
          <dt class="text-slate-500">{{ $t('datapoints.table.tags') }}</dt>
          <dd class="flex flex-wrap gap-1">
            <Badge v-for="t in dp.tags" :key="t" variant="default" size="xs">{{ t }}</Badge>
            <span v-if="!dp.tags?.length" class="text-slate-500">—</span>
          </dd>
          <dt class="text-slate-500">{{ $t('datapoints.detail.persistValue') }}</dt>
          <dd>
            <Badge :variant="dp.persist_value ? 'success' : 'muted'" size="xs">{{ dp.persist_value ? $t('common.yes') : $t('common.no') }}</Badge>
          </dd>
          <dt class="text-slate-500">{{ $t('datapoints.detail.recordHistory') }}</dt>
          <dd>
            <Badge :variant="dp.record_history ? 'success' : 'muted'" size="xs" data-testid="badge-record-history">{{ dp.record_history ? $t('common.active') : $t('common.disabled') }}</Badge>
          </dd>
          <dt class="text-slate-500">{{ $t('datapoints.detail.createdAt') }}</dt>   <dd class="text-slate-400 text-xs">{{ fmtDateTime(dp.created_at) }}</dd>
          <dt class="text-slate-500">{{ $t('datapoints.detail.updatedAt') }}</dt>   <dd class="text-slate-400 text-xs">{{ fmtDateTime(dp.updated_at) }}</dd>
        </dl>
        <div class="flex gap-3 mt-5">
          <button v-if="!dp.system" @click="showEdit = true" class="btn-secondary btn-sm" data-testid="btn-edit-dp">{{ $t('common.edit') }}</button>
          <RouterLink :to="`/history?dp=${dp.id}`" class="btn-secondary btn-sm">{{ $t('datapoints.detail.historyLink') }}</RouterLink>
        </div>
      </div>
    </div>

    <!-- Hierarchie-Zuordnungen -->
    <DataPointHierarchyCard :dp-id="id" />

    <!-- Verknüpfungen -->
    <div class="card">
      <div class="card-header">
        <h3 class="font-semibold text-slate-800 dark:text-slate-100 text-sm">{{ $t('datapoints.detail.adapterBindings') }}</h3>
        <div class="flex items-center gap-2">
          <HelpButton help-id="datapoints-detail-bindings" />
          <button @click="openNewBinding" class="btn-primary btn-sm" data-testid="btn-add-binding">
            <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/></svg>
            {{ $t('datapoints.detail.addBinding') }}
          </button>
        </div>
      </div>
      <div class="card-body">
        <div v-if="bindingsLoading" class="flex justify-center py-4"><Spinner /></div>
        <div v-else-if="!bindings.length" class="text-center text-slate-500 text-sm py-4">{{ $t('datapoints.detail.noBindings') }}</div>
        <div v-else class="flex flex-col gap-2">
          <div v-for="b in bindings" :key="b.id" class="flex items-center gap-3 p-3 bg-surface-700 rounded-lg">
            <div class="flex-1 min-w-0">
              <div class="flex items-center gap-2">
                <span class="text-sm font-medium text-slate-700 dark:text-slate-200">{{ b.adapter_type }}</span>
                <Badge :variant="bindingBadgeVariant(b)" size="xs">
                  {{ bindingDirectionLabel(b) }}
                </Badge>
                <Badge v-if="!b.enabled" variant="danger" size="xs">{{ $t('datapoints.detail.bindingDisabled') }}</Badge>
                <span v-if="missingCapability[b.id]" :title="$t('adapters.httpApi.sharing.capabilityMissingTitle', { capability: missingCapability[b.id] })" data-testid="binding-capability-missing">
                  <Badge variant="warning" size="xs">{{ $t('adapters.httpApi.sharing.capabilityMissing') }}</Badge>
                </span>
              </div>
              <div v-if="b.adapter_type?.toUpperCase() === 'KNX'" class="mt-2 flex flex-col gap-2" data-testid="datapoint-knx-context">
                <GaStyleNotice />
                <div v-if="knxContextLoading" class="text-xs text-slate-500">
                  {{ $t('common.loading') }}
                </div>
                <div
                  v-for="ga in bindingKnxGroupAddresses(b)"
                  :key="`${b.id}:${ga.role}:${ga.address}`"
                  class="rounded border border-slate-200 dark:border-slate-700 px-2 py-1.5"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="font-mono text-xs text-blue-600 dark:text-blue-300" data-testid="datapoint-knx-ga">{{ formatGa(ga.address, knxProject.groupAddressStyle) }}</span>
                    <Badge variant="muted" size="xs">{{ knxRoleLabel(ga.role) }}</Badge>
                    <span class="truncate text-xs text-slate-700 dark:text-slate-200">{{ knxGaLabel(ga.address) }}</span>
                    <span v-if="knxGaContext(ga.address)?.dpt" class="font-mono text-xs text-slate-500">{{ knxGaContext(ga.address).dpt }}</span>
                  </div>
                  <div v-if="knxGaContext(ga.address)?.devices?.length" class="mt-1 flex flex-col gap-1">
                    <div
                      v-for="device in knxGaContext(ga.address).devices"
                      :key="`${ga.address}:${device.pa}`"
                      class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs text-slate-500"
                      data-testid="datapoint-knx-device"
                    >
                      <span class="font-mono text-slate-700 dark:text-slate-200" data-testid="datapoint-knx-device-pa">{{ device.pa }}</span>
                      <span v-if="device.name" class="text-slate-700 dark:text-slate-200" data-testid="datapoint-knx-device-name">{{ device.name }}</span>
                      <span v-if="device.comm_objects?.length" data-testid="datapoint-knx-device-comm-objects">
                        · {{ device.comm_objects.map(co => [co.number, co.name].filter(Boolean).join(' ')).filter(Boolean).join(', ') }}
                      </span>
                    </div>
                  </div>
                  <div v-else class="mt-1 text-xs text-slate-500">{{ $t('datapoints.detail.knxNoDevices') }}</div>
                  <!-- Group address health (#1474): admin-only like its API -->
                  <KnxGroupAddressHealth
                    v-if="knxGaHealth(ga.address)"
                    class="mt-2 border-t border-slate-200 pt-2 dark:border-slate-700"
                    :health="knxGaHealth(ga.address)"
                    :instances="knxInstances"
                    @changed="loadGaHealth"
                  />
                </div>
                <div v-if="!bindingKnxGroupAddresses(b).length" class="text-xs text-slate-500 font-mono truncate">
                  {{ JSON.stringify(b.config) }}
                </div>
              </div>
              <div v-else class="text-xs text-slate-500 font-mono mt-1 truncate">{{ JSON.stringify(b.config) }}</div>
            </div>
            <div class="flex gap-1 shrink-0">
              <button @click="openEditBinding(b)" class="btn-icon" :title="$t('common.edit')" data-testid="btn-edit-binding">
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z"/></svg>
              </button>
              <button @click="confirmDeleteBinding(b)" class="btn-icon text-red-400" :title="$t('common.delete')">
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"/></svg>
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Logic Verknüpfungen -->
    <div class="card">
      <div class="card-header">
        <h3 class="font-semibold text-slate-800 dark:text-slate-100 text-sm">{{ $t('datapoints.detail.logicBindings') }}</h3>
        <HelpButton help-id="datapoints-detail-logic" />
      </div>
      <div class="card-body">
        <div v-if="logicUsagesLoading" class="flex justify-center py-4"><Spinner /></div>
        <div v-else-if="!logicUsages.length" class="text-center text-slate-500 text-sm py-4">
          {{ $t('datapoints.detail.noLogicBindings') }}
        </div>
        <div v-else class="flex flex-col gap-2">
          <div v-for="u in logicUsages" :key="u.node_id" class="flex items-center gap-3 p-3 bg-surface-700 rounded-lg">
            <div class="flex-1 min-w-0">
              <div class="flex items-center gap-2">
                <span class="text-sm font-medium text-slate-700 dark:text-slate-200">{{ u.graph_name }}</span>
                <Badge :variant="u.direction === 'SOURCE' ? 'info' : 'warning'" size="xs">
                  {{ u.direction === 'SOURCE' ? $t('datapoints.detail.bindingRead') : $t('datapoints.detail.bindingWrite') }}
                </Badge>
                <Badge v-if="!u.graph_enabled" variant="muted" size="xs">{{ $t('datapoints.detail.graphDisabled') }}</Badge>
              </div>
              <div class="text-xs text-slate-500 mt-1">
                {{ u.direction === 'SOURCE' ? $t('datapoints.detail.logicReads') : $t('datapoints.detail.logicWrites') }}
              </div>
            </div>
            <RouterLink :to="`/logic?graph=${u.graph_id}`" class="btn-icon shrink-0" :title="$t('datapoints.detail.openLogicSheet')">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14"/></svg>
            </RouterLink>
          </div>
        </div>
      </div>
    </div>

    <!-- Edit Objekt Modal -->
    <Modal v-model="showEdit" :title="$t('datapoints.form.editTitle')">
      <template #header-actions>
        <HelpButton help-id="datapoints-form" />
      </template>
      <DataPointForm :initial="dp" :datatypes="dpStore.datatypes" :save-handler="onEditSave" @cancel="showEdit = false" />
    </Modal>

    <!-- Binding form Modal -->
    <Modal v-model="showBindingForm" :title="editBinding ? $t('datapoints.detail.bindingModalEdit') : $t('datapoints.detail.bindingModalNew')" max-width="xl">
      <BindingForm :dp-id="id" :initial="editBinding" :dp-persist-value="dp?.persist_value ?? false" :dp-data-type="dp?.data_type ?? 'UNKNOWN'" :dp-unit="dp?.unit ?? ''" :dp-system="dp?.system === true" @save="onBindingSave" @cancel="showBindingForm = false" />
    </Modal>

    <!-- Delete binding confirm -->
    <ConfirmDialog v-model="showBindingConfirm" :title="$t('adapters.binding.delete')"
      :message="$t('adapters.binding.deleteConfirm')"
      :confirm-label="$t('common.delete')" @confirm="doDeleteBinding" />
  </div>

  <div v-else class="flex justify-center py-20"><Spinner size="lg" /></div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { adapterApi, dpApi, knxHealthApi, logicApi } from '@/api/client'
import { useDatapointStore } from '@/stores/datapoints'
import { useWebSocketStore } from '@/stores/websocket'
import { useKnxProjectStore } from '@/stores/knxProject'
import { formatGa } from '@/utils/groupAddress'
import GaStyleNotice from '@/components/ui/GaStyleNotice.vue'
import { useTz } from '@/composables/useTz'
import { useRegionalFormat } from '@/composables/useRegionalFormat'
import Badge          from '@/components/ui/Badge.vue'
import Spinner        from '@/components/ui/Spinner.vue'
import Modal          from '@/components/ui/Modal.vue'
import HelpButton     from '@/components/ui/HelpButton.vue'
import ConfirmDialog  from '@/components/ui/ConfirmDialog.vue'
import DataPointForm          from '@/components/datapoints/DataPointForm.vue'
import BindingForm            from '@/components/datapoints/BindingForm.vue'
import DataPointHierarchyCard from '@/components/datapoints/DataPointHierarchyCard.vue'
import KnxGroupAddressHealth from '@/components/knx/KnxGroupAddressHealth.vue'
import { useAuthStore } from '@/stores/auth'

const props   = defineProps({ id: { type: String, required: true } })
const { t } = useI18n()
// Timestamps follow the configured timezone and date/time format (issue #1073).
const { fmtDateTime } = useTz()
const { fmtNumber } = useRegionalFormat()
const dpStore = useDatapointStore()
const ws      = useWebSocketStore()
const knxProject = useKnxProjectStore()
const auth = useAuthStore()

const dp                  = ref(null)
const bindings            = ref([])
const bindingsLoading     = ref(false)
const bindingsLoaded      = ref(false)
const knxContext          = ref(null)
const knxContextLoading   = ref(false)
const gaHealth            = ref({})
const knxInstances        = ref([])
const logicUsages         = ref([])
const logicUsagesLoading  = ref(false)
const showEdit            = ref(false)
const showBindingForm = ref(false)
const showBindingConfirm = ref(false)
const editBinding     = ref(null)
const deleteBindingTarget = ref(null)
const writeDraft      = ref('')
const writeBusy       = ref(false)
const writeFeedback   = ref(null)
let unsubWs = null

const liveState  = computed(() => ws.liveValues[props.id])
const currentRawValue = computed(() => liveState.value?.value ?? dp.value?.value)
const displayVal = computed(() => {
  // Display only — numbers use the configured regional format (issue #1073),
  // while the edit field below keeps the raw, locale-neutral value.
  const v = currentRawValue.value
  if (v === null || v === undefined) return '—'
  const text = typeof v === 'number' && Number.isFinite(v) ? fmtNumber(v) : String(v)
  return dp.value?.unit ? `${text} ${dp.value.unit}` : text
})
const activeBindings = computed(() => bindings.value.filter(b => b.enabled))
const activeWritableBindings = computed(() => activeBindings.value.filter(b => b.adapter_type !== 'MESSAGE'))
const canWriteValue = computed(() =>
  bindingsLoaded.value && (activeWritableBindings.value.length === 0 || activeWritableBindings.value.some(b => ['DEST', 'BOTH'].includes(b.direction)))
)
watch(currentRawValue, (value) => {
  if (!writeBusy.value && value !== undefined && value !== null) writeDraft.value = String(value)
})

onMounted(async () => {
  await dpStore.loadDatatypes()
  const { data } = await dpApi.get(props.id)
  dp.value = data
  if (data.value !== undefined && data.value !== null) writeDraft.value = String(data.value)
  ws.subscribe([props.id])
  unsubWs = ws.onValue((id, value, quality) => {
    if (id === props.id && dp.value) { dp.value.value = value; dp.value.quality = quality }
  })
  await Promise.all([loadBindings(), loadLogicUsages(), loadKnxContext(), knxProject.load()])
})
onUnmounted(() => unsubWs?.())

function bindingBadgeVariant(binding) {
  if (binding.adapter_type === 'MESSAGE') return 'info'
  return binding.direction === 'SOURCE' ? 'info' : binding.direction === 'DEST' ? 'warning' : 'success'
}

function bindingDirectionLabel(binding) {
  if (binding.direction === 'SOURCE') return t('datapoints.detail.bindingRead')
  if (binding.direction === 'DEST') return t('datapoints.detail.bindingWrite')
  return t('datapoints.detail.bindingReadWrite')
}

async function loadBindings() {
  bindingsLoading.value = true
  bindingsLoaded.value = false
  try {
    const { data } = await dpApi.listBindings(props.id)
    bindings.value = data
    bindingsLoaded.value = true
  }
  finally { bindingsLoading.value = false }
  await Promise.all([loadGaHealth(), loadMissingCapabilities()])
}

// An HTTP_API binding whose capability the instance's profile no longer has delivers nothing (#1617).
const missingCapability = ref({})

async function loadMissingCapabilities() {
  const httpApi = bindings.value.filter(b => b.adapter_type === 'HTTP_API' && b.adapter_instance_id)
  const profiles = {}
  await Promise.all([...new Set(httpApi.map(b => b.adapter_instance_id))].map(async (id) => {
    try {
      profiles[id] = (await adapterApi.getInstance(id)).data.config?.profile?.capabilities ?? null
    } catch {
      profiles[id] = null // best effort: without the profile there is nothing to say
    }
  }))
  missingCapability.value = Object.fromEntries(httpApi
    .filter(b => profiles[b.adapter_instance_id] && b.config?.capability && !(b.config.capability in profiles[b.adapter_instance_id]))
    .map(b => [b.id, b.config.capability]))
}

// Health of the bound group addresses (#1474); best effort and admin-only, like its API.
async function loadGaHealth() {
  const addresses = [...new Set(
    bindings.value
      .filter(b => b.adapter_type?.toUpperCase() === 'KNX')
      .flatMap(b => bindingKnxGroupAddresses(b).map(ga => ga.address)),
  )]
  if (!auth.isAdmin || !addresses.length) {
    gaHealth.value = {}
    return
  }
  try {
    const [health, instances] = await Promise.all([knxHealthApi.groupAddresses(addresses), knxHealthApi.instances()])
    gaHealth.value = Object.fromEntries(health.data.map(item => [item.group_address, item]))
    knxInstances.value = instances.data
  } catch {
    gaHealth.value = {}
  }
}

async function loadKnxContext() {
  knxContextLoading.value = true
  try {
    const { data } = await dpApi.knxContext(props.id)
    knxContext.value = data
  } catch {
    knxContext.value = { datapoint_id: props.id, group_addresses: [] }
  } finally {
    knxContextLoading.value = false
  }
}

async function loadLogicUsages() {
  logicUsagesLoading.value = true
  try { const { data } = await logicApi.datapointUsages(props.id); logicUsages.value = data }
  finally { logicUsagesLoading.value = false }
}

async function onEditSave(payload) {
  const updated = await dpStore.update(props.id, payload)
  dp.value = updated
  showEdit.value = false   // only reached if no error thrown
}

// Clear any binding left over from a previous edit, else the form would update it instead of creating one (#1312).
function openNewBinding() { editBinding.value = null; showBindingForm.value = true }
function openEditBinding(b) { editBinding.value = b; showBindingForm.value = true }
async function onBindingSave() { showBindingForm.value = false; await Promise.all([loadBindings(), loadKnxContext()]) }

function confirmDeleteBinding(b) { deleteBindingTarget.value = b; showBindingConfirm.value = true }
async function doDeleteBinding() {
  await dpApi.deleteBinding(props.id, deleteBindingTarget.value.id)
  await Promise.all([loadBindings(), loadKnxContext()])
}

function bindingKnxGroupAddresses(binding) {
  const cfg = binding?.config || {}
  const pairs = [
    { role: 'group_address', address: cfg.group_address },
    { role: 'state_group_address', address: cfg.state_group_address },
  ]
  const seen = new Set()
  return pairs
    .map(item => ({ ...item, address: String(item.address || '').trim() }))
    .filter((item) => {
      const key = `${item.role}:${item.address}`
      if (!item.address || seen.has(key)) return false
      seen.add(key)
      return true
    })
}

function knxGaContext(address) {
  return (knxContext.value?.group_addresses || []).find(item => item.address === address)
}

// Lookup by address (#1474): returns the health object, never the address itself.
function knxGaHealth(address) {
  return gaHealth.value[address]
}

function knxGaLabel(address) {
  const ctx = knxGaContext(address)
  return ctx?.name || ctx?.description || t('datapoints.detail.knxUnnamedGa')
}

function knxRoleLabel(role) {
  return role === 'state_group_address' ? t('datapoints.detail.knxStateGa') : t('datapoints.detail.knxMainGa')
}

function coerceWriteValue(raw) {
  if (dp.value?.data_type === 'BOOLEAN') return raw === true || raw === 'true' || raw === '1' || raw === 1
  if (dp.value?.data_type === 'INTEGER') return Number.parseInt(raw, 10)
  if (dp.value?.data_type === 'FLOAT') return Number.parseFloat(raw)
  if (dp.value?.data_type === 'DATE') return coerceDate(raw)
  if (dp.value?.data_type === 'TIME') return coerceTime(raw)
  if (dp.value?.data_type === 'DATETIME') return coerceDateTime(raw)
  return raw
}

function coerceDate(raw) {
  const value = String(raw).trim()
  const match = value.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!match) throw new Error(t('datapoints.detail.invalidTemporal'))
  const [, year, month, day] = match.map(Number)
  const dt = new Date(Date.UTC(year, month - 1, day))
  if (dt.getUTCFullYear() !== year || dt.getUTCMonth() !== month - 1 || dt.getUTCDate() !== day) {
    throw new Error(t('datapoints.detail.invalidTemporal'))
  }
  return value
}

function coerceTime(raw) {
  const value = String(raw).trim()
  const match = value.match(/^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(?:\.\d{1,6})?)?$/)
  if (!match) throw new Error(t('datapoints.detail.invalidTemporal'))
  return value
}

function coerceDateTime(raw) {
  const value = String(raw).trim()
  if (!value || Number.isNaN(Date.parse(value))) throw new Error(t('datapoints.detail.invalidTemporal'))
  return value
}

async function writeDetailValue(raw) {
  writeBusy.value = true
  writeFeedback.value = null
  try {
    const value = coerceWriteValue(raw)
    if (['INTEGER', 'FLOAT'].includes(dp.value?.data_type) && Number.isNaN(value)) {
      throw new Error(t('datapoints.detail.invalidNumber'))
    }
    await dpStore.writeValue(props.id, value)
    if (dp.value) {
      dp.value.value = value
      dp.value.quality = 'good'
    }
    writeDraft.value = String(value)
    writeFeedback.value = { type: 'success', text: t('datapoints.detail.writtenSuccess') }
  } catch (err) {
    writeFeedback.value = {
      type: 'error',
      text: err?.message || t('datapoints.detail.writeError'),
    }
  } finally {
    writeBusy.value = false
  }
}

function qualityVariant(q) {
  return q === 'good' ? 'success' : q === 'bad' ? 'danger' : q === 'uncertain' ? 'warning' : 'muted'
}
function qualityLabel(q) {
  return q === 'good' ? t('datapoints.quality.good') : q === 'bad' ? t('datapoints.quality.bad') : q === 'uncertain' ? t('datapoints.quality.uncertain') : q
}
</script>
