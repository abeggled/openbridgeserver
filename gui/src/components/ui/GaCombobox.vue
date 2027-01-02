<template>
  <div class="relative" ref="container" @focusout="onFocusOut">
    <input
      :id="inputId"
      v-model="query"
      @focus="onFocus"
      @keydown.down.prevent="moveDown"
      @keydown.up.prevent="moveUp"
      @keydown.enter.prevent="selectActive"
      @keydown.escape="close"
      :placeholder="effectivePlaceholder"
      :class="['input pr-8', invalid ? 'border-red-500 focus:border-red-500 focus:ring-red-500' : '']"
      :aria-invalid="invalid"
      autocomplete="off"
    />
    <GaStyleNotice v-if="styleNotice" class="mt-1" />
    <!-- Clear button -->
    <button v-if="query" type="button" @click="clear"
      class="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-700 dark:hover:text-slate-300">
      <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/>
      </svg>
    </button>

    <!-- Dropdown -->
    <div v-if="open && (suggestions.length || loading || noResults)"
      class="absolute z-50 mt-1 w-full bg-white dark:bg-surface-800 border border-slate-200 dark:border-slate-700 rounded-lg shadow-xl max-h-64 overflow-y-auto">

      <!-- Loading -->
      <div v-if="loading" class="px-3 py-2 text-xs text-slate-500 flex items-center gap-2">
        <svg class="w-3 h-3 animate-spin" fill="none" viewBox="0 0 24 24">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"/>
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z"/>
        </svg>
        {{ $t('adapters.bindingForm.groupAddressLoading') }}
      </div>

      <!-- No results -->
      <div v-else-if="noResults" class="px-3 py-2 text-xs text-slate-500">
        {{ $t('adapters.bindingForm.groupAddressNoResults') }}
        <span v-if="!hasImport" class="block mt-0.5 text-slate-600">{{ $t('adapters.bindingForm.groupAddressNoImport') }}</span>
      </div>

      <!-- Suggestions -->
      <ul v-else>
        <li v-for="(ga, i) in suggestions" :key="ga.address"
          @click="select(ga)"
          @mouseenter="activeIndex = i"
          :class="['px-3 py-2 cursor-pointer flex items-start gap-2 text-sm transition-colors',
            i === activeIndex ? 'bg-blue-600/20 text-slate-800 dark:text-slate-100' : 'text-slate-600 dark:text-slate-300 hover:bg-slate-100/80 dark:hover:bg-slate-700/50']">
          <span class="font-mono text-xs text-blue-400 mt-0.5 shrink-0 w-14">{{ formatGa(ga.address, knxProject.groupAddressStyle) }}</span>
          <span class="flex-1 min-w-0">
            <span class="truncate block">{{ ga.name }}</span>
            <span v-if="ga.description" class="text-xs text-slate-500 truncate block">{{ ga.description }}</span>
          </span>
          <span v-if="ga.dpt" class="text-xs text-slate-500 shrink-0 mt-0.5">{{ ga.dpt }}</span>
        </li>
      </ul>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, onMounted, onUnmounted, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { knxprojApi } from '@/api/client'
import { useKnxProjectStore } from '@/stores/knxProject'
import { formatGa } from '@/utils/groupAddress'
import GaStyleNotice from '@/components/ui/GaStyleNotice.vue'

const { t } = useI18n()

const props = defineProps({
  modelValue: { type: String, default: '' },
  placeholder: { type: String, default: null },
  invalid: { type: Boolean, default: false },
  inputId: { type: String, default: undefined },
  // A form with several of these fields shows the project style notice only once.
  styleNotice: { type: Boolean, default: true },
})
const emit = defineEmits(['update:modelValue', 'select'])

// Addresses are shown in the project's style (#1296); the backend normalizes what is saved.
const knxProject  = useKnxProjectStore()
const shown       = (address) => formatGa(address || '', knxProject.groupAddressStyle)
const query       = ref(shown(props.modelValue))
const suggestions = ref([])
const loading     = ref(false)
const noResults   = ref(false)
const hasImport   = ref(true)
const open        = ref(false)
const activeIndex = ref(-1)
const container   = ref(null)

let debounceTimer = null
// What the user typed or picked last: its echo through v-model is not rewritten.
let lastEmitted = null
let syncing = false

const effectivePlaceholder = computed(() => props.placeholder ?? t('adapters.bindingForm.groupAddressPlaceholder', { example: shown('1/2/3') }))

// Sync modelValue → query when the parent changes it, or the project style arrives
function syncFromModel() {
  const text = shown(props.modelValue)
  if (props.modelValue === lastEmitted) return
  if (text === query.value) return
  syncing = true
  query.value = text
}
watch(() => props.modelValue, syncFromModel)
watch(() => knxProject.groupAddressStyle, syncFromModel)

// Suche beim Tippen
watch(query, val => {
  if (syncing) {
    syncing = false
    return
  }
  lastEmitted = val
  emit('update:modelValue', val)
  clearTimeout(debounceTimer)
  if (!val || val.length < 1) {
    suggestions.value = []
    noResults.value = false
    return
  }
  loading.value = true
  open.value = true
  debounceTimer = setTimeout(() => doSearch(val), 250)
})

async function doSearch(q) {
  try {
    const { data } = await knxprojApi.listGA({ q, size: 20 })
    suggestions.value = data.items || []
    noResults.value   = suggestions.value.length === 0
    if (suggestions.value.length > 0) hasImport.value = true
    activeIndex.value = -1
  } catch {
    suggestions.value = []
    noResults.value = true
  } finally {
    loading.value = false
  }
}

async function onFocus() {
  // Beim ersten Fokus: prüfen ob GAs vorhanden
  if (!query.value) {
    try {
      const { data } = await knxprojApi.listGA({ size: 1 })
      hasImport.value = (data.total || 0) > 0
    } catch {}
    return // text typed meanwhile searches on its own; the focus may be gone by now
  }
  open.value = true
  doSearch(query.value)
}

function select(ga) {
  lastEmitted = ga.address
  syncing = shown(ga.address) !== query.value
  query.value = shown(ga.address)
  emit('update:modelValue', ga.address)
  emit('select', ga)
  close()
}

function clear() {
  query.value = ''
  emit('update:modelValue', '')
  suggestions.value = []
  noResults.value = false
  open.value = false
}

function close() {
  open.value = false
  activeIndex.value = -1
}

function moveDown() {
  if (!open.value) return
  activeIndex.value = Math.min(activeIndex.value + 1, suggestions.value.length - 1)
}

function moveUp() {
  activeIndex.value = Math.max(activeIndex.value - 1, 0)
}

function selectActive() {
  if (activeIndex.value >= 0 && suggestions.value[activeIndex.value]) {
    select(suggestions.value[activeIndex.value])
  }
}

// Tabbing on closes the dropdown, it would cover the field below (#1625). Without a
// relatedTarget the focus went nowhere, e.g. on mousedown on a suggestion: keep it open.
function onFocusOut(e) {
  if (e.relatedTarget && !container.value.contains(e.relatedTarget)) close()
}

// Klick ausserhalb schliesst Dropdown
function onClickOutside(e) {
  if (container.value && !container.value.contains(e.target)) close()
}
onMounted(() => {
  document.addEventListener('mousedown', onClickOutside)
  knxProject.load()
})
onUnmounted(() => document.removeEventListener('mousedown', onClickOutside))
</script>
