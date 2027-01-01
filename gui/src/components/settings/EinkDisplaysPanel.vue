<template>
  <form class="card" @submit.prevent="save">
    <div class="card-header flex items-center justify-between gap-3">
      <h3 class="text-sm font-semibold">{{ $t('settings.einkDisplays.title') }}</h3>
      <div class="flex items-center gap-2">
        <HelpButton help-id="settings-eink-displays" />
        <button type="button" class="btn-primary btn-sm" :disabled="!loaded || saving || devices.length >= 50" @click="addDevice">
          {{ $t('settings.einkDisplays.add') }}
        </button>
      </div>
    </div>
    <div v-if="loading" class="card-body"><Spinner /></div>
    <div v-else-if="loaded" class="card-body space-y-4">
      <div class="grid gap-3 sm:grid-cols-2">
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.server') }}</span>
          <input v-model.trim="baseUrl" :disabled="saving" type="url" class="input" :required="devices.length > 0" :placeholder="$t('settings.einkDisplays.serverExample')" />
          <span class="text-xs text-slate-500">{{ $t('settings.einkDisplays.serverHint') }}</span>
        </label>
      </div>
      <p v-if="!devices.length" class="text-sm text-slate-500">{{ $t('settings.einkDisplays.empty') }}</p>
      <fieldset v-for="(device, index) in devices" :key="device.key" class="grid gap-3 rounded-lg border border-slate-200 p-4 sm:grid-cols-2 dark:border-slate-700">
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.name') }}</span>
          <input v-model.trim="device.name" :disabled="saving" class="input" required maxlength="80" />
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.mac') }}</span>
          <input v-model.trim="device.mac" :disabled="saving" class="input font-mono" required :pattern="macPattern" :placeholder="$t('settings.einkDisplays.macExample')" />
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.protocol') }}</span>
          <select v-model="device.protocol" :disabled="saving" class="input">
            <option value="trmnl">{{ $t('settings.einkDisplays.trmnl') }}</option>
          </select>
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.page') }}</span>
          <select v-model="device.page_id" :disabled="saving" class="input" required>
            <option value="" disabled>{{ $t('settings.einkDisplays.selectPage') }}</option>
            <option v-if="device.page_id && !pages.some(page => page.id === device.page_id)" :value="device.page_id" disabled>
              {{ $t('settings.einkDisplays.unavailablePage') }}
            </option>
            <option v-for="page in pages" :key="page.id" :value="page.id">{{ page.label }}</option>
          </select>
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.width') }}</span>
          <input v-model.number="device.width" :disabled="saving" type="number" class="input" required min="64" max="2400" />
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.height') }}</span>
          <input v-model.number="device.height" :disabled="saving" type="number" class="input" required min="64" max="2400" />
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.aspect') }}</span>
          <select v-model="device.aspect_ratio" :disabled="saving" class="input">
            <option value="native">{{ $t('settings.einkDisplays.native') }}</option>
            <option v-for="ratio in aspectOptions(device)" :key="ratio" :value="ratio">{{ ratio }}</option>
          </select>
        </label>
        <label class="form-group">
          <span class="label">{{ $t('settings.einkDisplays.refresh') }}</span>
          <input v-model.number="device.refresh_rate" :disabled="saving" type="number" class="input" required min="60" max="86400" />
        </label>
        <div class="flex justify-end sm:col-span-2">
          <button type="button" class="btn-secondary btn-sm" :disabled="saving" @click="devices.splice(index, 1)">{{ $t('common.delete') }}</button>
        </div>
      </fieldset>
      <p v-if="devices.length && !pages.length" class="text-sm text-amber-600">{{ $t('settings.einkDisplays.noPages') }}</p>
      <div class="flex justify-end">
        <button type="submit" class="btn-primary" :disabled="saving || hasUnavailablePage">{{ $t('common.save') }}</button>
      </div>
    </div>
    <p v-if="message" class="card-body text-sm" role="status">{{ $t(message) }}</p>
  </form>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { einkDisplaysApi, visuDevicesApi } from '@/api/client'
import HelpButton from '@/components/ui/HelpButton.vue'
import Spinner from '@/components/ui/Spinner.vue'

const baseUrl = ref('')
const devices = ref([])
const pages = ref([])
let revision = null
const loaded = ref(false)
const loading = ref(true)
const saving = ref(false)
const message = ref('')
const macPattern = '([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|[0-9A-Fa-f]{12}'
const ratios = ['5:3', '16:9', '4:3', '1:1', '3:4', '9:16']
let nextKey = 0

const hasUnavailablePage = computed(() => devices.value.some(device => !pages.value.some(page => page.id === device.page_id)))

function aspectOptions(device) {
  return device.aspect_ratio === 'native' || ratios.includes(device.aspect_ratio) ? ratios : [...ratios, device.aspect_ratio]
}

function addDevice() {
  devices.value.push({ key: nextKey++, name: '', mac: '', protocol: 'trmnl', page_id: '', width: 800, height: 480, aspect_ratio: 'native', refresh_rate: 300 })
}

function loadSettings(config) {
  baseUrl.value = config.base_url ?? ''
  revision = config.revision
  devices.value = config.devices.map(device => ({ ...device, key: nextKey++ }))
}

function renderablePages(nodes) {
  const children = new Map()
  for (const node of nodes) {
    const parent = node.parent_id ?? null
    if (!children.has(parent)) children.set(parent, [])
    children.get(parent).push(node)
  }
  const visit = (parent, prefix, inherited) => (children.get(parent) ?? []).flatMap(node => {
    const label = prefix ? `${prefix} › ${node.name}` : node.name
    const access = node.access ?? inherited
    const page = node.type === 'PAGE' && ['public', 'readonly'].includes(access) ? [{ id: node.id, label }] : []
    return [...page, ...visit(node.id, label, access)]
  })
  return visit(null, '', 'public')
}

async function save() {
  saving.value = true
  message.value = ''
  try {
    const { data } = await einkDisplaysApi.update({
      base_url: baseUrl.value || null,
      revision,
      devices: devices.value.map(({ key, ...device }) => device),
    })
    loadSettings(data)
    message.value = 'settings.einkDisplays.saved'
  } catch (error) {
    message.value = error.response?.status === 409 ? 'settings.einkDisplays.conflict' : 'settings.einkDisplays.saveError'
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  try {
    const [config, tree] = await Promise.all([einkDisplaysApi.get(), visuDevicesApi.pages()])
    loadSettings(config.data)
    pages.value = renderablePages(tree.data)
    loaded.value = true
  } catch {
    message.value = 'settings.einkDisplays.loadError'
  } finally {
    loading.value = false
  }
})
</script>
