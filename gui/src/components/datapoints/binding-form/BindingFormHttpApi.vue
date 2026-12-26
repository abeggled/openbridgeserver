<template>
  <div class="flex items-center justify-between">
    <div class="section-header">{{ $t('adapters.bindingForm.httpApiSection') }}</div>
    <HelpButton help-id="adapters-http-api" compact />
  </div>

  <p v-if="!profile" class="text-sm text-red-400" data-testid="http-api-no-profile">
    {{ $t('adapters.bindingForm.httpApiNoProfile') }}
  </p>

  <template v-else>
    <div class="form-group">
      <label class="label">{{ $t('adapters.bindingForm.httpApiCapability') }}</label>
      <select v-model="cfg.capability" class="input" required data-testid="http-api-capability">
        <option value="">{{ $t('adapters.bindingForm.httpApiSelectCapability') }}</option>
        <optgroup :label="$t('adapters.httpApi.kindPoll')">
          <option v-for="cap in polls" :key="cap.id" :value="cap.id">{{ cap.label || cap.id }}</option>
        </optgroup>
        <optgroup :label="$t('adapters.httpApi.kindCommand')">
          <option v-for="cap in commands" :key="cap.id" :value="cap.id">{{ cap.label || cap.id }}</option>
        </optgroup>
      </select>
      <p v-if="selected?.description" class="hint">{{ selected.description }}</p>
      <p v-if="selected" class="hint" data-testid="http-api-direction-hint">
        {{ selected.kind === 'poll'
          ? $t('adapters.bindingForm.httpApiPollHint', { seconds: selected.interval })
          : $t('adapters.bindingForm.httpApiCommandHint') }}
      </p>
    </div>

    <div v-for="field in bindingFields" :key="field.name" class="form-group">
      <label class="label">
        {{ field.label || field.name }}
        <span v-if="field.required && field.default == null" class="text-red-400 ml-0.5">*</span>
      </label>
      <select
        v-if="field.options"
        v-model="cfg.params[field.name]"
        class="input"
        :data-testid="`http-api-param-${field.name}`"
      >
        <option :value="undefined">{{ field.default != null ? $t('adapters.bindingForm.httpApiDefault', { value: field.default }) : '—' }}</option>
        <option v-for="option in field.options" :key="String(option)" :value="option">{{ option }}</option>
      </select>
      <input
        v-else-if="field.type === 'boolean'"
        v-model="cfg.params[field.name]"
        type="checkbox"
        class="w-4 h-4 rounded"
        :data-testid="`http-api-param-${field.name}`"
      />
      <input
        v-else-if="field.type === 'integer' || field.type === 'number'"
        v-model.number="cfg.params[field.name]"
        type="number"
        :step="field.type === 'integer' ? '1' : 'any'"
        class="input"
        :placeholder="field.default != null ? String(field.default) : ''"
        :data-testid="`http-api-param-${field.name}`"
      />
      <input
        v-else
        v-model="cfg.params[field.name]"
        class="input"
        :placeholder="field.default != null ? String(field.default) : ''"
        :data-testid="`http-api-param-${field.name}`"
      />
      <p v-if="field.description" class="hint">{{ field.description }}</p>
    </div>
  </template>
</template>

<script setup>
import { computed } from 'vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import { httpApiCapabilities, httpApiBindingFields } from '@/utils/httpApiProfile.js'

const props = defineProps({
  cfg:              { type: Object, required: true },
  selectedInstance: { type: Object, default: null },
})

const profile = computed(() => {
  const p = props.selectedInstance?.config?.profile
  return p && typeof p === 'object' ? p : null
})
const all = computed(() => httpApiCapabilities(profile.value))
const polls = computed(() => all.value.filter(cap => cap.kind === 'poll'))
const commands = computed(() => all.value.filter(cap => cap.kind === 'command'))
const selected = computed(() => all.value.find(cap => cap.id === props.cfg.capability) ?? null)
const bindingFields = computed(() => httpApiBindingFields(profile.value))
</script>
