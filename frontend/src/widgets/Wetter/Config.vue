<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import { buildOpenMeteoUrl, isOpenMeteoProvider, resolveProvider, WEATHER_PROVIDERS } from './weather'

const props = defineProps<{
  modelValue: Record<string, unknown>
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', val: Record<string, unknown>): void
}>()

const initialProvider = resolveProvider(props.modelValue)

const cfg = reactive({
  provider:                     initialProvider,
  latitude:                     (props.modelValue.latitude                     as number | null) ?? null,
  longitude:                    (props.modelValue.longitude                    as number | null) ?? null,
  label:                        (props.modelValue.label                        as string)  ?? '',
  // Bei Open-Meteo enthält `url` die generierte Adresse; die OpenWeatherMap-URL
  // liegt dann in `openweathermap_url`.
  url:                          ((isOpenMeteoProvider(initialProvider)
    ? props.modelValue.openweathermap_url
    : props.modelValue.url)                                                    as string)  ?? '',
  refreshInterval:              (props.modelValue.refreshInterval              as number)  ?? 600,
  units:                        (props.modelValue.units                        as string)  ?? 'metric',
  show_feels_like:              (props.modelValue.show_feels_like              as boolean) ?? true,
  show_humidity:                (props.modelValue.show_humidity                as boolean) ?? true,
  show_wind:                    (props.modelValue.show_wind                    as boolean) ?? true,
  show_pressure:                (props.modelValue.show_pressure                as boolean) ?? false,
  show_uvi:                     (props.modelValue.show_uvi                     as boolean) ?? false,
  show_clouds:                  (props.modelValue.show_clouds                  as boolean) ?? false,
  show_visibility:              (props.modelValue.show_visibility               as boolean) ?? false,
  show_sunrise_sunset:          (props.modelValue.show_sunrise_sunset          as boolean) ?? false,
  show_forecast:                (props.modelValue.show_forecast                as boolean) ?? true,
  forecast_days:                (props.modelValue.forecast_days                as number)  ?? 4,
  show_forecast_precipitation:  (props.modelValue.show_forecast_precipitation  as boolean) ?? true,
  show_alerts:                  (props.modelValue.show_alerts                  as boolean) ?? true,
})

const openMeteo = computed(() => isOpenMeteoProvider(cfg.provider))

// Bei Open-Meteo entsteht die URL aus Koordinaten und Einheiten. Sie wird
// trotzdem als `url` gespeichert: der Wetter-Proxy ruft nur URLs ab, die so auf
// der Seite konfiguriert sind. Die eingegebene OpenWeatherMap-URL wird dann als
// `openweathermap_url` mitgespeichert, damit sie auch nach erneutem Öffnen der
// Konfiguration für einen Wechsel zurück auf OpenWeatherMap erhalten bleibt.
// Der Server liefert dieses Feld nur an Bearbeitende aus und behält es beim
// Speichern, wenn es fehlt (obs/api/v1/weather_config.py).
watch(cfg, () => {
  if (!openMeteo.value) {
    emit('update:modelValue', { ...cfg })
    return
  }
  emit('update:modelValue', {
    ...cfg,
    url: buildOpenMeteoUrl(cfg.provider, cfg.latitude, cfg.longitude, cfg.units),
    openweathermap_url: cfg.url,
  })
}, { deep: true })
</script>

<template>
  <div class="space-y-4">

    <!-- Bezeichnung -->
    <div>
      <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.labelCity') }}</label>
      <input
        v-model="cfg.label"
        type="text"
        :placeholder="$t('widgets.wetter.labelPlaceholder')"
        class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
      />
      <p class="text-xs text-gray-600 mt-1">{{ $t('widgets.wetter.labelHint') }}</p>
    </div>

    <!-- Wetterdienst -->
    <div>
      <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.provider') }}</label>
      <select
        v-model="cfg.provider"
        data-testid="wetter-provider"
        class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
      >
        <option v-for="p in WEATHER_PROVIDERS" :key="p" :value="p">{{ $t(`widgets.wetter.providers.${p}`) }}</option>
      </select>
      <p class="text-xs text-gray-600 mt-1">{{ $t(`widgets.wetter.providerHints.${cfg.provider}`) }}</p>
    </div>

    <!-- Koordinaten (Open-Meteo) -->
    <div v-if="openMeteo">
      <div class="grid grid-cols-2 gap-2">
        <div>
          <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.latitude') }}</label>
          <input
            v-model.number="cfg.latitude"
            type="number"
            step="any"
            min="-90"
            max="90"
            data-testid="wetter-latitude"
            class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
          />
        </div>
        <div>
          <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.longitude') }}</label>
          <input
            v-model.number="cfg.longitude"
            type="number"
            step="any"
            min="-180"
            max="180"
            data-testid="wetter-longitude"
            class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
          />
        </div>
      </div>
      <p class="text-xs text-gray-600 mt-1">{{ $t('widgets.wetter.coordinatesHint') }}</p>
    </div>

    <!-- API-URL (OpenWeatherMap) -->
    <div v-else>
      <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.apiUrl') }}</label>
      <input
        v-model="cfg.url"
        type="text"
        placeholder="https://api.openweathermap.org/data/3.0/onecall?lat=47.37&lon=8.54&appid=…&units=metric&lang=de"
        class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 font-mono focus:outline-none focus:border-blue-500"
      />
      <p class="text-xs text-gray-600 mt-1">{{ $t('widgets.wetter.apiUrlHint') }}</p>
    </div>

    <!-- Einheiten & Aktualisierung -->
    <div class="grid grid-cols-2 gap-2">
      <div>
        <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.units') }}</label>
        <select
          v-model="cfg.units"
          class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
        >
          <option value="metric">{{ $t('widgets.wetter.unitsMetric') }}</option>
          <option value="imperial">{{ $t('widgets.wetter.unitsImperial') }}</option>
        </select>
        <p v-if="!openMeteo" class="text-xs text-gray-600 mt-1">{{ $t('widgets.wetter.unitsHint') }}</p>
      </div>
      <div>
        <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.refresh') }}</label>
        <input
          v-model.number="cfg.refreshInterval"
          type="number"
          min="60"
          max="86400"
          class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
        />
      </div>
    </div>

    <!-- Aktuelle Werte -->
    <div>
      <p class="text-xs text-gray-400 mb-2 font-medium">{{ $t('widgets.wetter.showCurrent') }}</p>
      <div class="grid grid-cols-2 gap-1.5">
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_feels_like" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.feelsLike') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_humidity" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.humidity') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_wind" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.wind') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_pressure" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.pressure') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_uvi" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.uvi') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_clouds" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.clouds') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_visibility" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.visibility') }}</span>
        </label>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_sunrise_sunset" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.sunriseSunset') }}</span>
        </label>
      </div>
    </div>

    <!-- Vorhersage -->
    <div>
      <label class="flex items-center gap-2 cursor-pointer mb-2">
        <input v-model="cfg.show_forecast" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
        <span class="text-xs text-gray-300 font-medium">{{ $t('widgets.wetter.showForecast') }}</span>
      </label>
      <div v-if="cfg.show_forecast" class="pl-4 space-y-2">
        <div>
          <label class="block text-xs text-gray-400 mb-1">{{ $t('widgets.wetter.forecastDays') }}</label>
          <input
            v-model.number="cfg.forecast_days"
            type="number"
            min="1"
            max="7"
            class="w-24 bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-blue-500"
          />
        </div>
        <label class="flex items-center gap-2 cursor-pointer">
          <input v-model="cfg.show_forecast_precipitation" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
          <span class="text-xs text-gray-300">{{ $t('widgets.wetter.precipitation') }}</span>
        </label>
      </div>
    </div>

    <!-- Warnungen (nur OpenWeatherMap liefert welche) -->
    <label v-if="!openMeteo" class="flex items-center gap-2 cursor-pointer">
      <input v-model="cfg.show_alerts" type="checkbox" class="rounded border-gray-600 bg-gray-800 text-blue-500" />
      <span class="text-xs text-gray-300">{{ $t('widgets.wetter.showAlerts') }}</span>
    </label>

  </div>
</template>
