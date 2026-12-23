<script setup lang="ts">
import { reactive, computed, watch } from 'vue'
import DataPointPicker from '@/components/DataPointPicker.vue'

const props = defineProps<{ modelValue: Record<string, unknown> }>()
const emit  = defineEmits<{ (e: 'update:modelValue', val: Record<string, unknown>): void }>()

const cfg = reactive({
  label:            (props.modelValue.label            as string)  ?? '',
  mode:             (props.modelValue.mode             as string)  ?? 'dimm',
  show_state_text:  (props.modelValue.show_state_text  as boolean) ?? true,
  dp_switch:        (props.modelValue.dp_switch        as string)  ?? '',
  dp_switch_status: (props.modelValue.dp_switch_status as string) ?? '',
  dp_dim:           (props.modelValue.dp_dim           as string) ?? '',
  dp_dim_status:    (props.modelValue.dp_dim_status    as string) ?? '',
  dp_tw:            (props.modelValue.dp_tw            as string) ?? '',
  dp_tw_status:     (props.modelValue.dp_tw_status     as string) ?? '',
  tw_warm_k:        (props.modelValue.tw_warm_k        as number) ?? 2700,
  tw_cold_k:        (props.modelValue.tw_cold_k        as number) ?? 6500,
  dp_r:             (props.modelValue.dp_r             as string) ?? '',
  dp_g:             (props.modelValue.dp_g             as string) ?? '',
  dp_b:             (props.modelValue.dp_b             as string) ?? '',
  dp_r_status:      (props.modelValue.dp_r_status      as string) ?? '',
  dp_g_status:      (props.modelValue.dp_g_status      as string) ?? '',
  dp_b_status:      (props.modelValue.dp_b_status      as string) ?? '',
  dp_w:             (props.modelValue.dp_w             as string) ?? '',
  dp_w_status:      (props.modelValue.dp_w_status      as string) ?? '',
  color_switch_mode: (props.modelValue.color_switch_mode as string) ?? 'switch',
})

const hasDim   = computed(() => ['dimm', 'tw', 'rgb', 'rgbw'].includes(cfg.mode))
const hasTw    = computed(() => cfg.mode === 'tw')
const hasColor = computed(() => ['rgb', 'rgbw'].includes(cfg.mode))
const hasWhite = computed(() => cfg.mode === 'rgbw')
const channelSwitching = computed(() => hasColor.value && cfg.color_switch_mode === 'channels')

watch(cfg, () => emit('update:modelValue', { ...cfg }), { deep: true })
</script>

<template>
  <div class="space-y-3">

    <!-- Beschriftung -->
    <div>
      <label class="block text-xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('widgets.common.label') }}</label>
      <input
        v-model="cfg.label"
        type="text"
        :placeholder="$t('widgets.licht.labelPlaceholder')"
        class="w-full bg-gray-50 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
      />
    </div>

    <!-- Modus -->
    <div>
      <label class="block text-xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('widgets.licht.type') }}</label>
      <select
        v-model="cfg.mode"
        class="w-full bg-gray-50 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
      >
        <option value="on_off">{{ $t('widgets.licht.typeOnOff') }}</option>
        <option value="dimm">{{ $t('widgets.licht.typeDimm') }}</option>
        <option value="tw">{{ $t('widgets.licht.typeTw') }}</option>
        <option value="rgb">{{ $t('widgets.licht.typeRgb') }}</option>
        <option value="rgbw">{{ $t('widgets.licht.typeRgbw') }}</option>
      </select>
    </div>

    <!-- Statustext -->
    <label class="flex items-center gap-2 cursor-pointer select-none">
      <input type="checkbox" v-model="cfg.show_state_text" class="rounded" />
      <span class="text-xs text-gray-500 dark:text-gray-400">{{ $t('widgets.licht.showStateText') }}</span>
    </label>

    <hr class="border-gray-200 dark:border-gray-700" />

    <!-- Schalten -->
    <p class="text-xs font-medium text-gray-600 dark:text-gray-400">{{ $t('widgets.licht.switch') }}</p>

    <!-- RGB/RGBW: Ein/Aus über Schaltobjekt oder über die Farbkanäle (#1373) -->
    <div v-if="hasColor">
      <label class="block text-xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('widgets.licht.switchMode') }}</label>
      <select
        v-model="cfg.color_switch_mode"
        data-testid="licht-switch-mode"
        class="w-full bg-gray-50 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
      >
        <option value="switch">{{ $t('widgets.licht.switchModeSwitch') }}</option>
        <option value="channels">{{ $t('widgets.licht.switchModeChannels') }}</option>
      </select>
      <p v-if="channelSwitching" data-testid="licht-switch-mode-hint" class="mt-1 text-xs text-gray-400 dark:text-gray-500">
        {{ $t('widgets.licht.switchModeChannelsHint') }}
      </p>
    </div>

    <DataPointPicker
      v-model="cfg.dp_switch"
      :label="channelSwitching ? $t('widgets.licht.dpSwitchSendOptional') : $t('widgets.licht.dpSwitchSend')"
      :compatible-types="['BOOLEAN']"
    />
    <DataPointPicker
      v-if="!channelSwitching"
      v-model="cfg.dp_switch_status"
      :label="$t('widgets.licht.dpSwitchStatus')"
      :compatible-types="['BOOLEAN']"
    />

    <!-- Dimmen -->
    <template v-if="hasDim">
      <hr class="border-gray-200 dark:border-gray-700" />
      <p class="text-xs font-medium text-gray-600 dark:text-gray-400">{{ $t('widgets.licht.brightness') }}</p>

      <DataPointPicker
        v-model="cfg.dp_dim"
        :label="$t('widgets.licht.dpDimSend')"
        :compatible-types="['FLOAT', 'INTEGER']"
      />
      <DataPointPicker
        v-model="cfg.dp_dim_status"
        :label="$t('widgets.licht.dpDimStatus')"
        :compatible-types="['FLOAT', 'INTEGER']"
      />
    </template>

    <!-- Tunable White -->
    <template v-if="hasTw">
      <hr class="border-gray-200 dark:border-gray-700" />
      <p class="text-xs font-medium text-gray-600 dark:text-gray-400">{{ $t('widgets.licht.colorTemp') }}</p>

      <div class="flex gap-2">
        <div class="flex-1">
          <label class="block text-xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('widgets.licht.warmK') }}</label>
          <input
            v-model.number="cfg.tw_warm_k"
            type="number" min="1000" max="10000" step="100"
            placeholder="2700"
            class="w-full bg-gray-50 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
          />
        </div>
        <div class="flex-1">
          <label class="block text-xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('widgets.licht.coldK') }}</label>
          <input
            v-model.number="cfg.tw_cold_k"
            type="number" min="1000" max="10000" step="100"
            placeholder="6500"
            class="w-full bg-gray-50 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
          />
        </div>
      </div>

      <DataPointPicker
        v-model="cfg.dp_tw"
        :label="$t('widgets.licht.dpTwSend')"
        :compatible-types="['FLOAT', 'INTEGER']"
      />
      <DataPointPicker
        v-model="cfg.dp_tw_status"
        :label="$t('widgets.licht.dpTwStatus')"
        :compatible-types="['FLOAT', 'INTEGER']"
      />
    </template>

    <!-- RGB -->
    <template v-if="hasColor">
      <hr class="border-gray-200 dark:border-gray-700" />
      <p class="text-xs font-medium text-gray-600 dark:text-gray-400">{{ $t('widgets.licht.rgb') }}</p>

      <DataPointPicker v-model="cfg.dp_r" :label="$t('widgets.licht.dpRSend')"  :compatible-types="['FLOAT', 'INTEGER']" />
      <DataPointPicker v-model="cfg.dp_g" :label="$t('widgets.licht.dpGSend')" :compatible-types="['FLOAT', 'INTEGER']" />
      <DataPointPicker v-model="cfg.dp_b" :label="$t('widgets.licht.dpBSend')" :compatible-types="['FLOAT', 'INTEGER']" />

      <DataPointPicker v-model="cfg.dp_r_status" :label="$t('widgets.licht.dpRStatus')"  :compatible-types="['FLOAT', 'INTEGER']" />
      <DataPointPicker v-model="cfg.dp_g_status" :label="$t('widgets.licht.dpGStatus')" :compatible-types="['FLOAT', 'INTEGER']" />
      <DataPointPicker v-model="cfg.dp_b_status" :label="$t('widgets.licht.dpBStatus')" :compatible-types="['FLOAT', 'INTEGER']" />
    </template>

    <!-- White channel (RGBW) -->
    <template v-if="hasWhite">
      <hr class="border-gray-200 dark:border-gray-700" />
      <p class="text-xs font-medium text-gray-600 dark:text-gray-400">{{ $t('widgets.licht.white') }}</p>

      <DataPointPicker
        v-model="cfg.dp_w"
        :label="$t('widgets.licht.dpWSend')"
        :compatible-types="['FLOAT', 'INTEGER']"
      />
      <DataPointPicker
        v-model="cfg.dp_w_status"
        :label="$t('widgets.licht.dpWStatus')"
        :compatible-types="['FLOAT', 'INTEGER']"
      />
    </template>

  </div>
</template>
