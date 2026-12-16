<template>
  <div class="flex items-center justify-between">
    <div class="section-header grow">{{ $t('adapters.bindingForm.modbusSection') }}</div>
    <HelpButton help-id="adapters-modbus-string" compact />
  </div>
  <div class="grid gap-4" :class="isString ? 'grid-cols-4' : 'grid-cols-3'">
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.addressLabel') }}</label>
      <input v-model.number="cfg.address" type="number" min="0" max="65535" class="input" required />
    </div>
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.registerTypeLabel') }}</label>
      <select v-model="cfg.register_type" class="input" data-testid="modbus-register-type">
        <option value="holding">{{ $t('adapters.bindingForm.modbusHoldingRegister') }}</option>
        <option value="input">{{ $t('adapters.bindingForm.modbusInputRegister') }}</option>
        <option v-if="!isString" value="coil">Coil</option>
        <option v-if="!isString" value="discrete_input">{{ $t('adapters.bindingForm.modbusDiscreteInput') }}</option>
      </select>
    </div>
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.dataFormatLabel') }}</label>
      <select v-model="cfg.data_format" class="input" data-testid="modbus-data-format">
        <optgroup label="16-Bit">
          <option value="uint16">UINT16</option>
          <option value="int16">INT16</option>
        </optgroup>
        <optgroup label="32-Bit">
          <option value="uint32">UINT32</option>
          <option value="int32">INT32</option>
          <option value="float32">FLOAT32</option>
        </optgroup>
        <optgroup label="64-Bit">
          <option value="uint64">UINT64</option>
          <option value="int64">INT64</option>
        </optgroup>
        <optgroup v-if="offerString" :label="$t('adapters.bindingForm.modbusTextGroup')">
          <option value="string">{{ $t('adapters.bindingForm.modbusFormatString') }}</option>
        </optgroup>
      </select>
    </div>
    <div v-if="isString" class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.registerCountLabel') }} *</label>
      <input
        v-model.number="cfg.count"
        type="number" min="1" :max="STRING_MAX_REGISTERS" class="input" required
        data-testid="modbus-string-count"
      />
      <p class="hint">{{ $t('adapters.bindingForm.modbusStringCountHint', { n: STRING_MAX_REGISTERS }) }}</p>
    </div>
  </div>
  <p v-if="isString" class="hint" data-testid="modbus-string-hint">{{ $t('adapters.bindingForm.modbusStringHint') }}</p>
  <div class="optional-divider">{{ $t('adapters.binding.optionalSettings') }}</div>
  <div class="grid gap-4" :class="isString ? 'grid-cols-2' : 'grid-cols-4'">
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.unitIdLabel') }}</label>
      <input v-model.number="cfg.unit_id" type="number" min="0" max="255" class="input" />
      <p class="hint">{{ $t('adapters.bindingForm.defaultN', { n: '1' }) }}</p>
    </div>
    <div v-if="!isString" class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.registerCountLabel') }}</label>
      <input v-model.number="cfg.count" type="number" min="1" max="125" class="input" />
      <p class="hint">{{ $t('adapters.bindingForm.defaultN', { n: '1' }) }}</p>
    </div>
    <div v-if="!isString" class="form-group" data-testid="modbus-scale">
      <label class="label">{{ $t('adapters.bindingForm.scaleLabel') }}</label>
      <input v-model.number="cfg.scale_factor" type="number" step="any" class="input" />
      <p class="hint">{{ $t('adapters.bindingForm.defaultN', { n: '1.0' }) }}</p>
    </div>
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.intervalSecondsLabel') }}</label>
      <input v-model.number="cfg.poll_interval" type="number" step="0.1" min="0.1" class="input" />
      <p class="hint">{{ $t('adapters.bindingForm.defaultN', { n: '1.0' }) }}</p>
    </div>
  </div>
  <div class="grid grid-cols-2 gap-4">
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.byteOrderLabel') }}</label>
      <select v-model="cfg.byte_order" class="input">
        <option value="big">{{ $t('adapters.bindingForm.bigEndian') }}</option>
        <option value="little">{{ $t('adapters.bindingForm.littleEndian') }}</option>
      </select>
      <p v-if="isString" class="hint">{{ $t('adapters.bindingForm.modbusStringByteOrderHint') }}</p>
    </div>
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.wordOrderLabel') }}</label>
      <select v-model="cfg.word_order" class="input" data-testid="modbus-word-order">
        <option value="big">{{ isString ? $t('adapters.bindingForm.modbusStringAscending') : $t('adapters.bindingForm.bigEndian') }}</option>
        <option value="little">{{ isString ? $t('adapters.bindingForm.modbusStringDescending') : $t('adapters.bindingForm.littleEndian') }}</option>
      </select>
      <p v-if="isString" class="hint">{{ $t('adapters.bindingForm.modbusStringWordOrderHint') }}</p>
    </div>
  </div>
</template>

<script setup>
import { computed, watch } from 'vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import { MODBUS_STRING_MAX_REGISTERS as STRING_MAX_REGISTERS, isModbusStringFormat } from '@/utils/modbusBinding'

const props = defineProps({
  cfg: { type: Object, required: true },
  // DataPoint.data_type: a text register (#1548) only feeds a STRING object.
  dpDataType: { type: String, default: 'UNKNOWN' },
  // False when the binding cannot read (a system DataPoint only feeds DEST bindings).
  readAllowed: { type: Boolean, default: true },
  // Owned by the parent form so the register type a text replaced outlives this
  // form when the user switches to another adapter and back (#1548).
  textMemo: { type: Object, default: () => ({ registerTypeBefore: null }) },
})

const isString = computed(() => isModbusStringFormat(props.cfg))
// A stored text binding keeps its option even if the object type has changed since.
const offerString = computed(() => (props.dpDataType === 'STRING' && props.readAllowed) || isString.value)

// A text is read from holding or input registers only. Leaving the text format
// again restores the register type it replaced, unless the user chose another one.
const memo = props.textMemo
watch(isString, string => {
  if (string) {
    memo.registerTypeBefore = ['holding', 'input'].includes(props.cfg.register_type) ? null : props.cfg.register_type
    if (memo.registerTypeBefore) props.cfg.register_type = 'holding'
  } else if (memo.registerTypeBefore && props.cfg.register_type === 'holding') {
    props.cfg.register_type = memo.registerTypeBefore
  }
})
// Any register type chosen in text mode other than the automatic switch above is
// the user's own choice, even if it ends on holding again: nothing to restore then.
watch(() => props.cfg.register_type, (type, previous) => {
  const automatic = previous === memo.registerTypeBefore && type === 'holding'
  if (isString.value && !automatic) memo.registerTypeBefore = null
})
</script>
