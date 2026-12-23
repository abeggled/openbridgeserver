<template>
  <div class="flex flex-col gap-3 p-3 rounded-lg border border-slate-200 dark:border-slate-700/60" data-testid="modbus-unit-check">
    <div class="flex items-end gap-3 flex-wrap">
      <div class="form-group">
        <label class="label" :for="`modbus-unit-${instanceId}`">{{ $t('adapters.modbusTcp.unitIdLabel') }}</label>
        <input
          :id="`modbus-unit-${instanceId}`"
          type="number"
          min="1"
          max="247"
          class="input w-32"
          :value="modelValue"
          data-testid="modbus-unit-id"
          @input="onInput"
        />
      </div>
      <button v-if="!scanning" type="button" class="btn-secondary btn-sm" data-testid="modbus-unit-scan" :disabled="disabled" @click="scan">
        {{ $t('adapters.modbusTcp.scanStart') }}
      </button>
      <button v-else type="button" class="btn-secondary btn-sm" data-testid="modbus-unit-scan-cancel" @click="cancel">
        <Spinner size="xs" color="slate" />
        {{ $t('adapters.modbusTcp.scanCancel') }}
      </button>
      <div class="ml-auto"><HelpButton help-id="adapters-modbus-unit-check" /></div>
    </div>
    <p class="hint" data-testid="modbus-unit-hint">
      {{ $t(config.tls ? 'adapters.modbusTcp.unitIdHintTls' : 'adapters.modbusTcp.unitIdHintPlain') }}
      {{ $t('adapters.modbusTcp.scanHint') }}
    </p>

    <div v-if="state" class="flex flex-col gap-2 text-sm text-slate-600 dark:text-slate-300" data-testid="modbus-unit-scan-result">
      <span>{{ $t(`adapters.modbusTcp.scanState.${state}`, { scanned, total: LAST_UNIT }) }}</span>
      <div v-if="found.length" class="flex items-center gap-2 flex-wrap">
        <span>{{ $t('adapters.modbusTcp.scanFound') }}</span>
        <button
          v-for="unit in found"
          :key="unit"
          type="button"
          class="btn-secondary btn-sm"
          :title="$t('adapters.modbusTcp.scanUse', { unit })"
          :data-testid="`modbus-unit-found-${unit}`"
          @click="emit('update:modelValue', unit)"
        >{{ unit }}</button>
      </div>
      <span v-else-if="!scanning && state !== 'failed'">{{ $t('adapters.modbusTcp.scanNothingFound') }}</span>
      <span v-if="gateway" class="text-amber-600 dark:text-amber-400">{{ $t('adapters.modbusTcp.scanGateway', { n: gateway }) }}</span>
      <span v-if="untested" class="text-amber-600 dark:text-amber-400">{{ $t('adapters.modbusTcp.scanUntested', { n: untested }) }}</span>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { adapterApi } from '@/api/client'
import HelpButton from '@/components/ui/HelpButton.vue'
import Spinner from '@/components/ui/Spinner.vue'

const props = defineProps({
  instanceId: { type: [String, Number], required: true },
  config:     { type: Object, required: true },
  modelValue: { type: Number, default: null },
  disabled:   { type: Boolean, default: false },
})
// `failure` hands a failed scan request (TestResult or error) to the instance's feedback.
const emit = defineEmits(['update:modelValue', 'failure', 'scanning'])

const LAST_UNIT = 247
// Unit IDs per request: the server finishes a started block, so this bounds a cancel too.
const BLOCK = 8

const state    = ref(null)   // null | running | done | cancelled | failed
const scanned  = ref(0)
const found    = ref([])
const gateway  = ref(0)
const untested = ref(0)
const scanning = computed(() => state.value === 'running')
let abort = null

function onInput(event) {
  const typed = Number.parseInt(event.target.value, 10)
  if (Number.isNaN(typed)) {
    emit('update:modelValue', null)
    return
  }
  const unit = Math.min(Math.max(typed, 1), LAST_UNIT)
  event.target.value = unit
  emit('update:modelValue', unit)
}

async function scan() {
  const controller = new AbortController()
  abort = controller
  const config = { ...props.config }
  state.value = 'running'
  scanned.value = 0
  found.value = []
  gateway.value = 0
  untested.value = 0
  emit('scanning', true)
  try {
    for (let first = 1; first <= LAST_UNIT; first += BLOCK) {
      const last = Math.min(first + BLOCK - 1, LAST_UNIT)
      const { data } = await adapterApi.scanModbusUnits(props.instanceId, config, first, last, controller.signal)
      if (controller.signal.aborted) return
      if (!data.success) {
        state.value = 'failed'
        emit('failure', data)
        return
      }
      found.value.push(...data.units.answered)
      gateway.value += data.units.gateway.length
      untested.value += data.units.untested.length
      scanned.value = last
    }
    state.value = 'done'
  } catch (error) {
    if (controller.signal.aborted) return
    state.value = 'failed'
    emit('failure', error)
  } finally {
    emit('scanning', false)
  }
}

function cancel() {
  abort.abort()
  state.value = 'cancelled'
}

onBeforeUnmount(() => {
  // The aborted request settles after unmount, when the parent no longer hears `scanning`.
  emit('scanning', false)
  abort?.abort()
})
</script>
