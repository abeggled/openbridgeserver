<template>
  <div class="flex flex-col gap-4" data-testid="http-api-config-form">
    <div class="flex justify-end -mb-2">
      <HelpButton help-id="adapters-http-api" />
    </div>

    <div class="form-group">
      <label class="label">{{ $t('adapters.httpApi.baseUrl') }} <span class="text-red-400 ml-0.5">*</span></label>
      <input
        :value="modelValue.base_url ?? ''"
        type="url"
        class="input font-mono text-sm"
        placeholder="https://api.example.com"
        data-testid="http-api-base-url"
        @input="patch({ base_url: $event.target.value })"
      />
      <p class="hint">{{ $t('adapters.httpApi.baseUrlHint') }}</p>
    </div>

    <div class="form-group">
      <div class="flex items-center gap-2">
        <input
          id="http-api-verify-tls"
          type="checkbox"
          class="w-4 h-4 rounded"
          :checked="modelValue.verify_tls !== false"
          data-testid="http-api-verify-tls"
          @change="patch({ verify_tls: $event.target.checked })"
        />
        <label for="http-api-verify-tls" class="text-sm text-slate-600 dark:text-slate-300">{{ $t('adapters.httpApi.verifyTls') }}</label>
      </div>
    </div>

    <div class="form-group">
      <div class="flex items-center justify-between">
        <label class="label">{{ $t('adapters.httpApi.profile') }} <span class="text-red-400 ml-0.5">*</span></label>
        <div class="flex items-center gap-2">
          <button type="button" class="btn-secondary px-3 py-1 text-xs" data-testid="http-api-profile-catalog" @click="catalogOpen = !catalogOpen">
            {{ $t('adapters.httpApi.catalog.open') }}
          </button>
          <label class="btn-secondary px-3 py-1 text-xs cursor-pointer">
            {{ $t('adapters.httpApi.loadFile') }}
            <input type="file" accept=".json,application/json" class="hidden" data-testid="http-api-profile-file" @change="loadFile" />
          </label>
        </div>
      </div>
      <HttpApiProfileCatalog v-if="catalogOpen" class="mb-2" @pick="onCatalogPick" />
      <textarea
        :value="profileText"
        rows="12"
        class="input font-mono text-xs"
        spellcheck="false"
        :placeholder="$t('adapters.httpApi.profilePlaceholder')"
        data-testid="http-api-profile"
        @input="onProfileText($event.target.value)"
      ></textarea>
      <p v-if="parseError" class="text-xs text-red-400 mt-1" data-testid="http-api-profile-error">
        {{ $t('adapters.httpApi.profileInvalidJson', { error: parseError }) }}
      </p>
      <p v-else class="hint">{{ $t('adapters.httpApi.profileHint') }}</p>
    </div>

    <div
      v-if="profile"
      class="p-3 rounded-lg bg-slate-100/80 dark:bg-slate-800/40 text-sm flex flex-col gap-1"
      data-testid="http-api-profile-summary"
    >
      <div class="font-medium text-slate-700 dark:text-slate-200">
        {{ profile.name }} <span class="text-slate-400 font-normal">{{ profile.version }}</span>
      </div>
      <div v-if="profile.author" class="text-xs text-slate-500">{{ $t('adapters.httpApi.author', { author: profile.author }) }}</div>
      <div v-if="modelValue.catalog_source" class="text-xs text-blue-500" data-testid="http-api-profile-origin">
        {{ $t('adapters.httpApi.catalog.picked', { id: modelValue.catalog_source.id }) }}
      </div>
      <div v-else-if="modelValue.profile_origin" class="text-xs text-slate-500" data-testid="http-api-profile-origin">
        {{ $t('adapters.httpApi.catalog.origin', { id: modelValue.profile_origin.id, version: modelValue.profile_origin.version }) }}
      </div>
      <ul class="text-xs text-slate-500 mt-1">
        <li v-for="cap in capabilities" :key="cap.id">
          <code class="text-blue-400">{{ cap.id }}</code>
          — {{ $t(cap.kind === 'poll' ? 'adapters.httpApi.kindPoll' : 'adapters.httpApi.kindCommand') }}
          · {{ cap.method }} {{ cap.path }}
        </li>
      </ul>
    </div>

    <template v-if="instanceFields.length">
      <div class="section-header">{{ $t('adapters.httpApi.instanceFields') }}</div>
      <div v-for="field in instanceFields" :key="field.name" class="form-group">
        <label class="label">
          {{ field.label || field.name }}
          <span v-if="field.required && field.default == null" class="text-red-400 ml-0.5">*</span>
        </label>
        <div v-if="field.type === 'boolean'" class="flex items-center gap-2">
          <input
            type="checkbox"
            class="w-4 h-4 rounded"
            :checked="values[field.name] === true"
            :data-testid="`http-api-value-${field.name}`"
            @change="setValue(field, $event.target.checked)"
          />
        </div>
        <input
          v-else
          :type="field.secret ? 'password' : (field.type === 'string' ? 'text' : 'number')"
          :step="field.type === 'integer' ? '1' : 'any'"
          :value="values[field.name] ?? ''"
          class="input"
          :autocomplete="field.secret ? 'new-password' : 'off'"
          :placeholder="field.default != null ? String(field.default) : ''"
          :data-testid="`http-api-value-${field.name}`"
          @input="setValue(field, $event.target.value)"
        />
        <p v-if="field.description" class="hint">{{ field.description }}</p>
        <p v-if="field.secret" class="hint">{{ $t('adapters.httpApi.secretHint') }}</p>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import HelpButton from '@/components/ui/HelpButton.vue'
import HttpApiProfileCatalog from '@/components/adapters/HttpApiProfileCatalog.vue'

const props = defineProps({
  modelValue: { type: Object, default: () => ({}) },
})
// `invalid`: the visible profile draft is no JSON, so the view must not save the stored profile instead.
const emit = defineEmits(['update:modelValue', 'invalid'])

function stringify(profile) {
  return profile ? JSON.stringify(profile, null, 2) : ''
}

const profileText = ref(stringify(props.modelValue.profile))
const parseError = ref('')
watch(parseError, (error) => emit('invalid', Boolean(error)))
onUnmounted(() => emit('invalid', false))

// An edit panel opened later brings its stored profile along.
watch(() => props.modelValue.profile, profile => {
  if (parseError.value) return
  let current = null
  try { current = profileText.value ? JSON.parse(profileText.value) : null } catch { /* the text is being edited */ }
  if (JSON.stringify(current) !== JSON.stringify(profile ?? null)) profileText.value = stringify(profile)
})

const profile = computed(() => {
  const p = props.modelValue.profile
  return p && typeof p === 'object' && !Array.isArray(p) ? p : null
})

const capabilities = computed(() => Object.entries(profile.value?.capabilities ?? {}).map(([id, cap]) => ({
  id,
  kind: cap?.kind,
  method: cap?.request?.method || 'GET',
  path: cap?.request?.path ?? '',
})))

const instanceFields = computed(() => Object.entries(profile.value?.instance_fields ?? {}).map(([name, spec]) => ({
  name,
  type: spec?.type ?? 'string',
  secret: spec?.secret === true,
  required: spec?.required !== false,
  default: spec?.default ?? null,
  label: spec?.label ?? '',
  description: spec?.description ?? '',
})))

const values = computed(() => props.modelValue.values ?? {})

function patch(changes) {
  emit('update:modelValue', { ...props.modelValue, ...changes })
}

// A profile from the catalog names its entry (catalog_source); the server checks it on save.
// Typing or a file afterwards makes it a profile of its own again.
function onProfileText(text, source = undefined) {
  profileText.value = text
  if (!text.trim()) {
    parseError.value = ''
    patch({ profile: null, catalog_source: undefined })
    return
  }
  try {
    const parsed = JSON.parse(text)
    parseError.value = ''
    // Values of fields the new profile no longer has would be refused by the server.
    const fields = parsed && typeof parsed === 'object' ? Object.keys(parsed.instance_fields ?? {}) : []
    const kept = Object.fromEntries(Object.entries(values.value).filter(([name]) => fields.includes(name)))
    patch({ profile: parsed, values: kept, catalog_source: source })
  } catch (err) {
    parseError.value = err.message
  }
}

function setValue(field, raw) {
  let value = raw
  if (field.type === 'integer' || field.type === 'number') {
    value = raw === '' ? null : Number(raw)
  }
  patch({ values: { ...values.value, [field.name]: value } })
}

const catalogOpen = ref(false)

function onCatalogPick({ profile: picked, source }) {
  onProfileText(stringify(picked), source)
  catalogOpen.value = false
}

async function loadFile(event) {
  const file = event.target.files?.[0]
  if (!file) return
  onProfileText(await file.text())
  event.target.value = ''
}
</script>
