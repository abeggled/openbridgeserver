<template>
  <div class="flex flex-col gap-3 border border-slate-200 dark:border-slate-700 rounded-lg p-3" data-testid="http-api-catalog">
    <div class="flex items-center gap-2">
      <h4 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ $t('adapters.httpApi.catalog.title') }}</h4>
      <HelpButton help-id="adapters-http-api-catalog" />
      <button class="btn-secondary btn-sm ml-auto" :disabled="loading" data-testid="http-api-catalog-refresh" @click="load(true)">
        <Spinner v-if="loading" size="xs" color="slate" />
        {{ $t('adapters.httpApi.catalog.refresh') }}
      </button>
      <button class="btn-secondary btn-sm" data-testid="http-api-catalog-settings-toggle" @click="settingsOpen = !settingsOpen">
        {{ $t('adapters.httpApi.catalog.settings') }}
      </button>
    </div>

    <!-- Settings: on/off and the URL of the index -->
    <div v-if="settingsOpen" class="flex flex-col gap-2 bg-slate-100/80 dark:bg-slate-800/40 rounded-lg p-3" data-testid="http-api-catalog-settings">
      <label class="flex items-center gap-2 text-sm text-slate-600 dark:text-slate-300">
        <input v-model="settings.enabled" type="checkbox" class="w-4 h-4 rounded" data-testid="http-api-catalog-enabled" />
        {{ $t('adapters.httpApi.catalog.enabled') }}
      </label>
      <div class="form-group">
        <label class="label">{{ $t('adapters.httpApi.catalog.url') }}</label>
        <input v-model="settings.url" type="url" class="input font-mono text-xs" data-testid="http-api-catalog-url" />
        <p class="hint">{{ $t('adapters.httpApi.catalog.urlHint') }}</p>
      </div>
      <div class="flex items-center gap-3">
        <span v-if="settingsError" class="text-xs text-red-400" data-testid="http-api-catalog-settings-error">{{ settingsError }}</span>
        <button class="btn-primary btn-sm ml-auto" :disabled="saving" data-testid="http-api-catalog-settings-save" @click="saveSettings">
          <Spinner v-if="saving" size="xs" color="white" />
          {{ $t('common.save') }}
        </button>
      </div>
    </div>

    <div v-if="error" class="p-3 bg-red-500/10 border border-red-500/30 rounded-lg text-sm text-red-400" data-testid="http-api-catalog-error">{{ error }}</div>
    <p v-else-if="listing && !listing.enabled" class="text-sm text-slate-500" data-testid="http-api-catalog-disabled">{{ $t('adapters.httpApi.catalog.disabled') }}</p>
    <template v-else-if="listing">
      <input v-model="query" type="search" class="input text-sm" :placeholder="$t('adapters.httpApi.catalog.search')" data-testid="http-api-catalog-search" />
      <p v-if="!shown.length" class="text-sm text-slate-500" data-testid="http-api-catalog-empty">{{ $t('adapters.httpApi.catalog.empty') }}</p>
      <div v-else class="border border-slate-200 dark:border-slate-700 rounded-lg max-h-72 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-700/50">
        <div v-for="e in shown" :key="e.id" class="px-3 py-2 flex items-start gap-2 text-sm min-w-0" :data-testid="`http-api-catalog-entry-${e.id}`">
          <div class="flex flex-col gap-0.5 min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="font-medium">{{ e.name }}</span>
              <span class="text-slate-500">{{ e.version }}</span>
              <Badge v-if="!e.compatible" variant="danger" size="xs">{{ $t('adapters.httpApi.catalog.incompatible') }}</Badge>
              <Badge v-else-if="e.update_available" variant="info" size="xs">{{ $t('adapters.httpApi.catalog.updateAvailable', { version: e.installed_version }) }}</Badge>
              <Badge v-else-if="e.installed_version" variant="muted" size="xs">{{ $t('adapters.httpApi.catalog.installed') }}</Badge>
              <Badge v-if="e.modified" variant="warning" size="xs">{{ $t('adapters.httpApi.catalog.modified') }}</Badge>
            </div>
            <div class="text-xs text-slate-500 truncate">
              <span class="font-mono">{{ e.id }}</span>
              <span v-if="e.author"> · {{ $t('adapters.httpApi.author', { author: e.author }) }}</span>
            </div>
            <p v-if="e.description" class="text-xs text-slate-500">{{ e.description }}</p>
          </div>
          <button
            class="btn-secondary btn-sm ml-auto shrink-0"
            :disabled="!e.compatible || busyEntry !== null"
            :data-testid="`http-api-catalog-pick-${e.id}`"
            @click="pick(e)"
          >
            <Spinner v-if="busyEntry === e.id" size="xs" color="slate" />
            {{ $t('adapters.httpApi.catalog.preview') }}
          </button>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { adapterApi } from '@/api/client'
import Badge from '@/components/ui/Badge.vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import Spinner from '@/components/ui/Spinner.vue'
import { httpApiErrorText } from '@/utils/httpApiProfile'

const props = defineProps({
  // Without an instance (the instance form) the catalog lists without "installed" marks.
  instance: { type: Object, default: null },
})
const emit = defineEmits(['pick'])
const { t } = useI18n()

const listing = ref(null)
const loading = ref(false)
const error = ref(null)
const query = ref('')
const busyEntry = ref(null)

const shown = computed(() => {
  const needle = query.value.trim().toLowerCase()
  const entries = listing.value.entries
  if (!needle) return entries
  return entries.filter(e => [e.id, e.name, e.author, e.description].some(text => text.toLowerCase().includes(needle)))
})

async function load(refresh = false) {
  loading.value = true
  error.value = null
  try {
    const { data } = props.instance
      ? await adapterApi.httpApiCatalog(props.instance.id, refresh)
      : await adapterApi.httpApiGlobalCatalog(refresh)
    listing.value = data
  } catch (e) {
    error.value = httpApiErrorText(e, t, 'adapters.httpApi.catalog.loadError')
  } finally {
    loading.value = false
  }
}

async function pick(entry) {
  busyEntry.value = entry.id
  error.value = null
  try {
    const { data } = props.instance
      ? await adapterApi.httpApiCatalogEntry(props.instance.id, entry.id)
      : await adapterApi.httpApiGlobalCatalogEntry(entry.id)
    emit('pick', { profile: data.profile, source: { id: data.entry.id, sha256: data.entry.sha256 } })
  } catch (e) {
    error.value = httpApiErrorText(e, t, 'adapters.httpApi.catalog.loadError')
  } finally {
    busyEntry.value = null
  }
}

// ── settings ────────────────────────────────────────────────────────────
const settingsOpen = ref(false)
const settings = reactive({ enabled: true, url: '' })
const saving = ref(false)
const settingsError = ref(null)

async function loadSettings() {
  try {
    const { data } = await adapterApi.httpApiCatalogSettings()
    Object.assign(settings, data)
  } catch (e) {
    settingsError.value = httpApiErrorText(e, t, 'adapters.httpApi.catalog.settingsLoadError')
  }
}

async function saveSettings() {
  saving.value = true
  settingsError.value = null
  try {
    const { data } = await adapterApi.httpApiSaveCatalogSettings({ enabled: settings.enabled, url: settings.url })
    Object.assign(settings, data)
    settingsOpen.value = false
    await load(true)
  } catch (e) {
    settingsError.value = httpApiErrorText(e, t, 'adapters.httpApi.catalog.settingsError')
  } finally {
    saving.value = false
  }
}

onMounted(() => Promise.all([load(), loadSettings()]))
</script>
