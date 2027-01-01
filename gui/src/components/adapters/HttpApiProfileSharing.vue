<template>
  <div class="flex flex-col gap-5" data-testid="http-api-sharing">
    <!-- Objects of the instance's profile -->
    <section class="flex flex-col gap-3">
      <div class="flex items-center gap-2">
        <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ $t('adapters.httpApi.sharing.objectsTitle') }}</h3>
        <HelpButton help-id="adapters-http-api-sharing" />
      </div>
      <p class="text-xs text-slate-500">{{ $t('adapters.httpApi.sharing.objectsHint') }}</p>
      <div v-if="objectsError" class="p-3 bg-red-500/10 border border-red-500/30 rounded-lg text-sm text-red-400" data-testid="http-api-objects-error">{{ objectsError }}</div>
      <p v-else-if="objectsLoaded && !objects.length" class="text-sm text-slate-500" data-testid="http-api-objects-empty">{{ $t('adapters.httpApi.sharing.noObjects') }}</p>
      <ObjectList v-if="objects.length" v-model="objectChoice" :objects="objects" test-prefix="http-api-object" />
      <div v-if="objects.length" class="flex items-center gap-3">
        <label v-if="hasDeleted(objects)" class="flex items-center gap-2 text-sm text-slate-600 dark:text-slate-300">
          <input v-model="objectRestore" type="checkbox" class="w-4 h-4 rounded" data-testid="http-api-objects-restore" />
          {{ $t('adapters.httpApi.sharing.restoreMissing') }}
        </label>
        <button class="btn-primary btn-sm ml-auto" :disabled="busy !== null || objectCount === 0" data-testid="http-api-objects-create" @click="createObjects">
          <Spinner v-if="busy === 'objects'" size="xs" color="white" />
          {{ $t('adapters.httpApi.sharing.createObjects', { n: objectCount }) }}
        </button>
      </div>
      <Result :result="objectsResult" test-id="http-api-objects-result" />
    </section>

    <!-- Share the profile -->
    <section class="flex flex-col gap-3 border-t border-slate-200 dark:border-slate-700 pt-4">
      <h3 class="text-sm font-semibold text-slate-700 dark:text-slate-200">{{ $t('adapters.httpApi.sharing.profileTitle') }}</h3>
      <p class="text-xs text-slate-500">{{ $t('adapters.httpApi.sharing.exportHint') }}</p>
      <div class="flex items-center gap-3 flex-wrap">
        <button class="btn-secondary btn-sm" :disabled="busy !== null" data-testid="http-api-export" @click="exportProfile">
          <Spinner v-if="busy === 'export'" size="xs" color="slate" />
          {{ $t('adapters.httpApi.sharing.export') }}
        </button>
        <button class="btn-secondary btn-sm" :disabled="busy !== null" data-testid="http-api-fixtures" @click="loadFixtures">
          <Spinner v-if="busy === 'fixtures'" size="xs" color="slate" />
          {{ $t('adapters.httpApi.fixtures.export') }}
        </button>
        <template v-if="isAdmin">
          <button class="btn-secondary btn-sm" :disabled="busy !== null" data-testid="http-api-import" @click="fileInput?.click()">
            {{ $t('adapters.httpApi.sharing.import') }}
          </button>
          <input ref="fileInput" type="file" accept=".json,application/json" class="hidden" data-testid="http-api-import-file" @change="onFile" />
          <button class="btn-secondary btn-sm" :disabled="busy !== null" data-testid="http-api-catalog-open" @click="catalogOpen = !catalogOpen">
            {{ $t('adapters.httpApi.catalog.open') }}
          </button>
        </template>
      </div>
      <HttpApiProfileCatalog v-if="isAdmin && catalogOpen" :instance="instance" @pick="onCatalogPick" />

      <!-- Test data for a shared profile: only what the profile reads -->
      <div v-if="fixtures" class="flex flex-col gap-2 border border-slate-200 dark:border-slate-700 rounded-lg p-3" data-testid="http-api-fixtures-preview">
        <p class="text-xs text-slate-500">{{ $t('adapters.httpApi.fixtures.hint') }}</p>
        <p v-if="fixtures.missing.length" class="text-xs text-amber-600 dark:text-amber-400" data-testid="http-api-fixtures-missing">
          {{ $t('adapters.httpApi.fixtures.missing', { capabilities: fixtures.missing.join(', ') }) }}
        </p>
        <pre class="text-xs font-mono bg-slate-100/80 dark:bg-slate-800/40 rounded p-2 max-h-60 overflow-auto">{{ fixturesText }}</pre>
        <div class="flex items-center gap-3">
          <button class="btn-secondary btn-sm" data-testid="http-api-fixtures-close" @click="fixtures = null">{{ $t('common.cancel') }}</button>
          <button class="btn-primary btn-sm ml-auto" :disabled="!fixtures.fixtures.answers.length" data-testid="http-api-fixtures-download" @click="downloadFixtures">
            {{ $t('adapters.httpApi.fixtures.download') }}
          </button>
        </div>
      </div>
      <div v-if="profileError" class="p-3 bg-red-500/10 border border-red-500/30 rounded-lg text-sm text-red-400" data-testid="http-api-profile-error">{{ profileError }}</div>

      <!-- Preview of an import or update -->
      <div v-if="preview" class="flex flex-col gap-3 border border-slate-200 dark:border-slate-700 rounded-lg p-3" data-testid="http-api-preview">
        <div class="text-sm">
          <Badge v-if="candidateSource" variant="info" size="xs" class="mr-1" data-testid="http-api-preview-from-catalog">{{ $t('adapters.httpApi.catalog.fromCatalog') }}</Badge>
          <span class="font-medium">{{ preview.name }}</span>
          <span class="text-slate-500"> {{ versionText }}</span>
          <span v-if="preview.author" class="text-slate-500"> · {{ $t('adapters.httpApi.author', { author: preview.author }) }}</span>
        </div>
        <p v-if="preview.description" class="text-xs text-slate-500">{{ preview.description }}</p>

        <div class="flex flex-col gap-1" data-testid="http-api-preview-capabilities">
          <div class="label">{{ $t('adapters.httpApi.sharing.capabilities') }}</div>
          <div v-for="c in preview.capabilities" :key="c.id" class="flex items-center gap-2 text-xs min-w-0" :data-testid="`http-api-capability-${c.id}`">
            <Badge :variant="CHANGE_VARIANT[c.change]" size="xs">{{ $t(`adapters.httpApi.sharing.change.${c.change}`) }}</Badge>
            <span class="font-mono">{{ c.id }}</span>
            <span class="text-slate-500 truncate">{{ c.label }}</span>
            <span class="ml-auto font-mono text-slate-500 truncate">{{ requestText(c) }}</span>
          </div>
        </div>

        <div v-if="preview.affected_bindings.length" class="p-3 bg-amber-500/10 border border-amber-500/30 rounded-lg text-sm flex flex-col gap-1" data-testid="http-api-affected">
          <div class="text-amber-600 dark:text-amber-400">{{ $t('adapters.httpApi.sharing.affectedHint', { n: preview.affected_bindings.length }) }}</div>
          <div v-for="b in preview.affected_bindings" :key="b.binding_id" class="text-xs" :data-testid="`http-api-affected-${b.binding_id}`">
            {{ b.datapoint_name || b.datapoint_id }} · <span class="font-mono">{{ b.capability }}</span>
            <span v-if="b.reason" class="text-slate-500"> · {{ b.reason }}</span>
          </div>
          <label class="flex items-center gap-2 text-sm mt-1">
            <input v-model="confirmRemoved" type="checkbox" class="w-4 h-4 rounded" data-testid="http-api-confirm-removed" />
            {{ $t('adapters.httpApi.sharing.confirmRemoved') }}
          </label>
        </div>

        <div v-if="preview.missing_values.length" class="flex flex-col gap-2" data-testid="http-api-missing-values">
          <div class="label">{{ $t('adapters.httpApi.sharing.missingValues') }}</div>
          <div v-for="name in preview.missing_values" :key="name" class="form-group">
            <label class="label">{{ fieldLabel(name) }}</label>
            <input
              v-if="fieldOf(name).type === 'boolean'"
              type="checkbox"
              class="w-4 h-4 rounded"
              :checked="values[name] === true"
              :data-testid="`http-api-value-${name}`"
              @change="values[name] = $event.target.checked"
            />
            <input
              v-else
              :type="fieldInputType(fieldOf(name))"
              :step="fieldOf(name).type === 'integer' ? '1' : 'any'"
              :value="values[name] ?? ''"
              :placeholder="fieldOf(name).default == null ? '' : String(fieldOf(name).default)"
              autocomplete="off"
              class="input text-sm"
              :data-testid="`http-api-value-${name}`"
              @input="values[name] = fieldValue(fieldOf(name), $event.target.value)"
            />
          </div>
        </div>

        <div v-if="preview.objects.length" class="flex flex-col gap-2">
          <div class="label">{{ $t('adapters.httpApi.sharing.objectsTitle') }}</div>
          <ObjectList v-model="previewChoice" :objects="preview.objects" test-prefix="http-api-preview-object" />
          <label v-if="hasDeleted(preview.objects)" class="flex items-center gap-2 text-sm text-slate-600 dark:text-slate-300">
            <input v-model="previewRestore" type="checkbox" class="w-4 h-4 rounded" data-testid="http-api-preview-restore" />
            {{ $t('adapters.httpApi.sharing.restoreMissing') }}
          </label>
        </div>

        <div class="flex items-center gap-3">
          <button class="btn-secondary btn-sm" :disabled="busy !== null" data-testid="http-api-preview-cancel" @click="resetPreview">{{ $t('common.cancel') }}</button>
          <button class="btn-primary btn-sm ml-auto" :disabled="busy !== null || !canApply" data-testid="http-api-apply" @click="apply">
            <Spinner v-if="busy === 'apply'" size="xs" color="white" />
            {{ $t('adapters.httpApi.sharing.apply', { n: previewChoice.length }) }}
          </button>
        </div>
      </div>
      <Result :result="applyResult" test-id="http-api-apply-result" />
    </section>
  </div>
</template>

<script setup>
import { computed, defineComponent, h, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { adapterApi } from '@/api/client'
import Badge from '@/components/ui/Badge.vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import { fieldInputType, fieldValue } from './httpApiFields'
import Spinner from '@/components/ui/Spinner.vue'
import HttpApiProfileCatalog from '@/components/adapters/HttpApiProfileCatalog.vue'
import { httpApiErrorText } from '@/utils/httpApiProfile'

const props = defineProps({
  instance: { type: Object, required: true },
  isAdmin: { type: Boolean, default: false },
})
const emit = defineEmits(['changed'])
const { t } = useI18n()

const STATUS_VARIANT = { new: 'success', exists: 'muted', deleted: 'warning' }
const CHANGE_VARIANT = { new: 'success', changed: 'info', unchanged: 'muted', removed: 'danger' }

/** A checkbox list of profile objects; only new ones can be chosen. */
const ObjectList = defineComponent({
  props: { objects: { type: Array, required: true }, modelValue: { type: Array, required: true }, testPrefix: { type: String, required: true } },
  emits: ['update:modelValue'],
  setup(listProps, { emit: listEmit }) {
    function toggle(id, on) {
      const rest = listProps.modelValue.filter(item => item !== id)
      listEmit('update:modelValue', on ? [...rest, id] : rest)
    }
    return () => h('div', { class: 'border border-slate-200 dark:border-slate-700 rounded-lg max-h-72 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-700/50' },
      listProps.objects.map(o => h('label', {
        key: o.object_id,
        class: ['px-3 py-2 flex items-center gap-2 text-sm min-w-0', o.status === 'new' ? '' : 'opacity-60'],
        'data-testid': `${listProps.testPrefix}-${o.object_id}`,
      }, [
        h('input', {
          type: 'checkbox',
          class: 'w-4 h-4 rounded',
          disabled: o.status !== 'new',
          checked: o.status === 'new' && listProps.modelValue.includes(o.object_id),
          onChange: event => toggle(o.object_id, event.target.checked),
        }),
        h(Badge, { variant: STATUS_VARIANT[o.status], size: 'xs' }, () => t(`adapters.httpApi.sharing.status.${o.status}`)),
        h('span', { class: 'truncate' }, o.name),
        h('span', { class: 'font-mono text-xs text-slate-500 truncate' }, o.capability),
        h('span', { class: 'ml-auto text-xs text-slate-500 shrink-0' }, [o.data_type, o.unit].filter(Boolean).join(' ')),
      ])))
  },
})

const Result = defineComponent({
  props: { result: { type: Object, default: null }, testId: { type: String, required: true } },
  setup(resultProps) {
    return () => resultProps.result && h('div', {
      class: 'p-3 bg-green-500/10 border border-green-500/30 rounded-lg text-sm text-green-500',
      'data-testid': resultProps.testId,
    }, [
      t('adapters.httpApi.sharing.created', { n: resultProps.result.created }),
      ...resultProps.result.errors.map(error => h('div', { key: error, class: 'text-red-400' }, error)),
    ])
  },
})

const busy = ref(null)
const fileInput = ref(null)

const errorText = (e, fallbackKey) => httpApiErrorText(e, t, fallbackKey)

const hasDeleted = list => list.some(o => o.status === 'deleted')
const proposedOf = list => list.filter(o => o.proposed).map(o => o.object_id)

// ── objects of the current profile ──────────────────────────────────────
const objects = ref([])
const objectsLoaded = ref(false)
const objectsError = ref(null)
const objectChoice = ref([])
const objectRestore = ref(false)
const objectsResult = ref(null)
const objectCount = computed(() => objectChoice.value.length + (objectRestore.value ? objects.value.filter(o => o.status === 'deleted').length : 0))

async function loadObjects() {
  objectsError.value = null
  try {
    const { data } = await adapterApi.httpApiObjectsPreview(props.instance.id)
    objects.value = data.objects
    objectChoice.value = proposedOf(data.objects)
  } catch (e) {
    objects.value = []
    objectsError.value = errorText(e, 'adapters.httpApi.sharing.loadError')
  } finally {
    objectsLoaded.value = true
  }
}

async function createObjects() {
  busy.value = 'objects'
  objectsError.value = null
  objectsResult.value = null
  try {
    const { data } = await adapterApi.httpApiCreateObjects(props.instance.id, { objects: objectChoice.value, restore_missing: objectRestore.value })
    objectsResult.value = data
    objects.value = data.objects
    objectChoice.value = []
    objectRestore.value = false
  } catch (e) {
    objectsError.value = errorText(e, 'adapters.httpApi.sharing.createError')
  } finally {
    busy.value = null
  }
}

// ── export ──────────────────────────────────────────────────────────────
const profileError = ref(null)

function fileName(profile) {
  const stem = `${profile.name || 'profile'}-${profile.version || '0'}`.replace(/[^\w.-]+/g, '_')
  return `${stem}.json`
}

function downloadText(text, name) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  URL.revokeObjectURL(url)
}

function download(data, name) {
  downloadText(JSON.stringify(data, null, 2) + '\n', name)
}

async function exportProfile() {
  busy.value = 'export'
  profileError.value = null
  try {
    const { data } = await adapterApi.httpApiExportProfile(props.instance.id)
    download(data, fileName(data))
  } catch (e) {
    profileError.value = errorText(e, 'adapters.httpApi.sharing.exportError')
  } finally {
    busy.value = null
  }
}

// ── test data ───────────────────────────────────────────────────────────
const fixtures = ref(null)
// Only shown with test data loaded. The server writes the file: through a JavaScript number an
// integer beyond 2**53 would change its last digits (review #1629).
const fixturesText = computed(() => fixtures.value.text)

async function loadFixtures() {
  busy.value = 'fixtures'
  profileError.value = null
  fixtures.value = null
  try {
    const { data } = await adapterApi.httpApiFixtures(props.instance.id)
    fixtures.value = data
  } catch (e) {
    profileError.value = errorText(e, 'adapters.httpApi.fixtures.error')
  } finally {
    busy.value = null
  }
}

function downloadFixtures() {
  downloadText(fixtures.value.text, 'fixtures.json')
}

// ── import / update ─────────────────────────────────────────────────────
const catalogOpen = ref(false)
const candidate = ref(null)
// The catalog entry the candidate came from; null for a file.
const candidateSource = ref(null)
const preview = ref(null)
const values = reactive({})
const previewChoice = ref([])
const previewRestore = ref(false)
const confirmRemoved = ref(false)
const applyResult = ref(null)

const versionText = computed(() => preview.value.previous_version === null || preview.value.previous_version === undefined
  ? preview.value.version
  : t('adapters.httpApi.sharing.versionUpdate', { from: preview.value.previous_version, to: preview.value.version }))
// Left empty, a field takes the profile's default, or stays without a value when it is optional (review #1620).
const isEmpty = name => String(values[name] ?? '') === ''
const mayStayEmpty = name => fieldOf(name).required === false || fieldOf(name).default != null
const canApply = computed(() => (!preview.value.affected_bindings.length || confirmRemoved.value)
  && preview.value.missing_values.every(name => !isEmpty(name) || mayStayEmpty(name)))

function fieldOf(name) {
  return candidate.value?.instance_fields?.[name] || {}
}
const fieldLabel = name => fieldOf(name).label || name

function requestText(c) {
  return [c.method, c.path].filter(Boolean).join(' ') + (c.query?.length ? `?${c.query.join('&')}` : '')
}

function resetPreview() {
  candidate.value = null
  candidateSource.value = null
  preview.value = null
  confirmRemoved.value = false
  previewRestore.value = false
  previewChoice.value = []
  for (const key of Object.keys(values)) delete values[key]
}

async function onFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  resetPreview()
  applyResult.value = null
  profileError.value = null
  let parsed
  try {
    parsed = JSON.parse(await file.text())
  } catch (e) {
    profileError.value = t('adapters.httpApi.profileInvalidJson', { error: e.message })
    return
  }
  await startPreview(parsed, null)
}

async function startPreview(profile, source) {
  busy.value = 'preview'
  try {
    const { data } = await adapterApi.httpApiProfilePreview(props.instance.id, { profile })
    candidate.value = profile
    candidateSource.value = source
    preview.value = data
    // A required checkbox shows "off": that is its value until it is ticked.
    for (const name of data.missing_values) {
      if (fieldOf(name).type === 'boolean') values[name] = false
    }
    previewChoice.value = proposedOf(data.objects)
  } catch (e) {
    profileError.value = errorText(e, 'adapters.httpApi.sharing.previewError')
  } finally {
    busy.value = null
  }
}

async function onCatalogPick({ profile, source }) {
  resetPreview()
  applyResult.value = null
  profileError.value = null
  await startPreview(profile, source)
}

async function apply() {
  busy.value = 'apply'
  profileError.value = null
  try {
    const body = {
      profile: candidate.value,
      // null drops the stored value that no longer fits: the server then takes the default.
      values: Object.fromEntries(preview.value.missing_values.map(name => [name, isEmpty(name) ? null : values[name]])),
      objects: previewChoice.value,
      restore_missing: previewRestore.value,
      confirm_removed_capabilities: confirmRemoved.value,
    }
    if (candidateSource.value) body.catalog = candidateSource.value
    const { data } = await adapterApi.httpApiApplyProfile(props.instance.id, body)
    applyResult.value = data
    resetPreview()
    emit('changed')
    await loadObjects()
  } catch (e) {
    profileError.value = errorText(e, 'adapters.httpApi.sharing.applyError')
  } finally {
    busy.value = null
  }
}

onMounted(loadObjects)
</script>
