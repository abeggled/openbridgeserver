<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useVisuStore } from '@/stores/visu'
import { useDatapointsStore } from '@/stores/datapoints'
import { useWebSocket } from '@/composables/useWebSocket'
import { useThemeStore } from '@/stores/theme'
import { useDeviceStore } from '@/stores/device'
import { WidgetRegistry } from '@/widgets/registry'
import MissingWidget from '@/widgets/MissingWidget.vue'
import Breadcrumb from '@/components/Breadcrumb.vue'
import NodeOverview from '@/components/NodeOverview.vue'
import AuthButton from '@/components/AuthButton.vue'
import { ApiRequestError, getJwt, getSessionToken, setWriteContext, clearWriteContext, visuBackgrounds as bgApi } from '@/api/client'
import {
  cssBackgroundPosition,
  cssBackgroundRepeat,
  cssBackgroundSize,
  parseBackgroundPresentation,
} from '@/utils/backgroundPresentation'
import type { WidgetInstance } from '@/types'
import { widgetPathProps } from '@/widgets/widgetPath'
import { isEmbedded } from '@/utils/embed'

// Alle Widgets registrieren (self-registering via import)
import '@/widgets/ValueDisplay/index'
import '@/widgets/Toggle/index'
import '@/widgets/ButtonGroup/index'
import '@/widgets/Slider/index'
import '@/widgets/Chart/index'
import '@/widgets/Link/index'
import '@/widgets/WidgetRef/index'
import '@/widgets/Info/index'
import '@/widgets/MessageArchive/index'
import '@/widgets/Text/index'
import '@/widgets/Zeitschaltuhr/index'
import '@/widgets/Rolladen/index'
import '@/widgets/Licht/index'
import '@/widgets/Fenster/index'
import '@/widgets/Energiefluss/index'
import '@/widgets/Kamera/index'
import '@/widgets/QrCode/index'
import '@/widgets/IFrame/index'
import '@/widgets/Uhr/index'
import '@/widgets/RTR/index'
import '@/widgets/Wetter/index'
import '@/widgets/Stufenschalter/index'
import '@/widgets/Grundriss/index'
import '@/widgets/HorizontalBar/index'
import '@/widgets/Terminliste/index'

const { t } = useI18n()
const props = defineProps<{ id: string }>()
const router = useRouter()
const visuStore = useVisuStore()
const device    = useDeviceStore()
const dpStore = useDatapointsStore()
const ws = useWebSocket()
const theme = useThemeStore()

const loading = ref(true)
const error = ref('')
// Als Alarm-Popup eingebettet: nur die Seite, ohne Kopfzeile.
const embedded = isEmbedded()

const node = computed(() => visuStore.getNode(props.id))
const isPage = computed(() => node.value?.type === 'PAGE')

/** Effektiven Zugangslevel ermitteln und den definierenden Knoten zurückgeben */
function resolveAccessNode(nodeId: string): { access: string; definingId: string } {
  let cur = visuStore.getNode(nodeId)
  while (cur) {
    if (cur.access !== null) return { access: cur.access, definingId: cur.id }
    cur = cur.parent_id ? visuStore.getNode(cur.parent_id) : undefined
  }
  return { access: 'public', definingId: nodeId }
}

/** Nur-Lesen-Modus: Seite hat access='readonly' (effektiv) */
const isReadOnly = computed(() => resolveAccessNode(props.id).access === 'readonly')
const widgets = computed<WidgetInstance[]>(() => visuStore.pageConfig?.widgets ?? [])
const widgetPageContext = computed(() => {
  const { definingId } = resolveAccessNode(props.id)
  return {
    pageId: props.id,
    sessionToken: getSessionToken(definingId) ?? undefined,
  }
})

// Kamera und Grundriss (mit Kamera-Mini-Widgets) nennen dem Proxy zusätzlich
// ihre Widget-ID, damit er bei gleicher URL die richtige Konfiguration nimmt (#1504).
function pageContextFor(w: WidgetInstance) {
  if (!['Kamera', 'Grundriss', 'Chart', 'ValueDisplay'].includes(w.type)) return {}
  return { ...widgetPageContext.value, ...widgetPathProps(w.type, w.id) }
}

// Haupt-Datenpunkt-IDs
const datapointIds = computed(() =>
  widgets.value.map((w) => w.datapoint_id).filter((id): id is string => !!id)
)

// Status-Datenpunkt-IDs (separater Rückmelde-DP)
const statusDpIds = computed(() =>
  widgets.value.map((w) => w.status_datapoint_id).filter((id): id is string => !!id)
)

// Extra-Datenpunkt-IDs aus Widget-Configs (z.B. Info-Widget)
const extraDpIds = computed(() => {
  const ids: string[] = []
  for (const w of widgets.value) {
    const def = WidgetRegistry.get(w.type)
    if (def?.getExtraDatapointIds) {
      ids.push(...def.getExtraDatapointIds(w.config))
    }
  }
  return ids
})

// Alle zu abonnierenden IDs (Haupt + Status + Extra, dedupliziert)
const allDpIds = computed(() => {
  const set = new Set([...datapointIds.value, ...statusDpIds.value, ...extraDpIds.value])
  return Array.from(set)
})

watch(allDpIds, (newIds, oldIds) => {
  const added = newIds.filter((id) => !oldIds?.includes(id))
  const removed = (oldIds ?? []).filter((id) => !newIds.includes(id))
  if (added.length) {
    dpStore.subscribe(added)
    dpStore.fetchInitialValues(added)
  }
  if (removed.length) dpStore.unsubscribe(removed)
}, { immediate: false })

// Ein Lauf kann auf den Breadcrumb warten, während die Erneuerung den Baum
// bereits neu geholt hat. Der Knoten taucht dann mitten im Lauf auf, dessen
// Ergebnis ihn noch nicht kennt — ohne Vormerkung gäbe es danach keine
// Änderung mehr, die einen zweiten Versuch auslösen könnte.
let loadRunning = false
let nodeAppearedWhileLoading = false
// Ein Lauf, der noch auf Baum, Breadcrumb oder Seite wartet, während die Seite
// schon gewechselt oder der Viewer geschlossen wurde, darf danach nichts mehr tun —
// vor allem keinen Verlaufseintrag der inzwischen offenen Seite ersetzen.
let loadGeneration = 0

// Die Anmeldeseite ersetzt den Verlaufseintrag der Seite und wird nach der Anmeldung
// ihrerseits durch die Seite ersetzt — sonst bliebe sie im Verlauf stehen, und
// „zurück“ (Link-Widget) landete auf ihr. Der PIN-Dialog bekommt die angeforderte
// Seite mit, denn `id` ist der Knoten, der den Schutz definiert (etwa der Ort).
function redirectToLogin() {
  router.replace({ name: 'login', query: { redirect: router.currentRoute.value.fullPath } })
}
function redirectToPin(definingId: string) {
  router.replace({ name: 'pin-auth', params: { id: definingId }, query: { redirect: router.currentRoute.value.fullPath } })
}

async function load() {
  const generation = ++loadGeneration
  const stale = () => generation !== loadGeneration
  loading.value = true
  error.value = ''
  loadRunning = true
  nodeAppearedWhileLoading = false
  let concealedProfileStart = false
  try {
    if (!visuStore.treeLoaded) await visuStore.loadTree()
    await visuStore.loadBreadcrumb(props.id)
    if (stale()) return

    const currentNode = visuStore.getNode(props.id)
    const { access: effectiveAccess, definingId } = resolveAccessNode(props.id)

    // Access-Check: protected → PIN-Auth (Vererbung berücksichtigen)
    if (effectiveAccess === 'protected' && !visuStore.hasSessionToken(definingId)) {
      redirectToPin(definingId)
      return
    }

    // Access-Check: user → JWT-Login erforderlich
    if (effectiveAccess === 'user' && !getJwt()) {
      redirectToLogin()
      return
    }

    if (currentNode?.type === 'PAGE') {
      await visuStore.loadPage(props.id, definingId)
      if (stale()) return
      // Write-Kontext für Backend-Autorisierung setzen (pageId + Session-Token + definingId)
      setWriteContext({
        pageId:       props.id,
        sessionToken: getSessionToken(definingId) ?? undefined,
        definingId,
      })
      ws.connect({
        pageId: props.id,
        sessionToken: getSessionToken(definingId) ?? undefined,
      })
      dpStore.subscribe(allDpIds.value)
      // Sofort aktuelle Werte per HTTP laden (unabhängig von WS-Status)
      await dpStore.fetchInitialValues(allDpIds.value)
    }
  } catch (e: unknown) {
    if (stale()) return
    concealedProfileStart = await isConcealedProfileStart(e)
    if (stale()) return
    if (!concealedProfileStart) error.value = e instanceof Error ? e.message : t('common.loadError')
  } finally {
    // Ein veralteter Lauf lässt den Zustand dem neueren.
    if (!stale()) {
      loading.value = false
      loadRunning = false
    }
  }
  // Ist der Knoten während des Ladens (etwa beim Warten auf die Profile) im Baum
  // aufgetaucht, geht der neue Versuch vor — er kennt den Zugriff, nicht der alte Stand.
  if (nodeAppearedWhileLoading) {
    nodeAppearedWhileLoading = false
    await load()
    return
  }
  if (concealedProfileStart) redirectToLogin()
}

// Die Startseite eines Geräteprofils, die laut Server existiert, aber im anonym
// gefilterten Baum fehlt, verlangt eine Anmeldung. Der Breadcrumb dazu antwortet
// ohne Anmeldung mit 404 — ohne diese Prüfung bliebe statt des Logins die
// Fehlerseite stehen.
const CONCEALED_STATUS = new Set([401, 403, 404])

async function isConcealedProfileStart(e: unknown): Promise<boolean> {
  if (getJwt()) return false
  // Nur ein Baum, der wirklich angekommen ist und den Knoten nicht enthält, sagt
  // „verborgen“. Ein Netzfehler oder ein 5xx (OBS startet gerade neu) sagt nichts
  // über den Zugriff — dann bleibt die Fehlerseite, nicht der Login.
  if (!visuStore.treeLoaded || visuStore.getNode(props.id)) return false
  if (!(e instanceof ApiRequestError) || !CONCEALED_STATUS.has(e.status ?? 0)) return false
  // Bei einem Direktaufruf der Seite können die Profile nach dem Baum eintreffen.
  await device.load()
  if (visuStore.getNode(props.id)) return false  // der Baum wurde derweil neu geholt
  const profile = device.profile
  return profile?.start_node_id === props.id && !profile.start_node_missing
}

// Session abgelaufen (z.B. nach Server-Neustart) — erneut laden; load() leitet zu PIN-Auth weiter
function onSessionExpired() { load() }

// Anmeldung endgültig weg. Die Viewer-Route trägt kein `requiresAuth`, der
// globale Handler im Router leitet hier also nicht um — eine Seite mit
// access='user' bliebe sonst ohne Sitzung stehen und würde stillschweigend
// keine Werte mehr nachführen. load() schickt sie zur Login-Route.
function onUnauthorized() {
  if (getJwt()) return
  // Fehlt der Knoten im Baum, stammt dieser aus der anonym gefilterten Sicht —
  // dann lässt sich gerade nicht belegen, dass die Seite öffentlich ist, und
  // der Viewer bliebe sonst auf seiner Fehlerseite stehen.
  const known = visuStore.getNode(props.id)
  if (known && resolveAccessNode(props.id).access !== 'user') return
  // Direkt umleiten statt über load(): das wartet zuerst auf den Breadcrumb,
  // den das Backend für einen verborgenen privaten Knoten ohne Anmeldung mit
  // 404 beantwortet — der Zugriffs-Check dahinter würde nie erreicht.
  redirectToLogin()
}

onMounted(() => {
  load()
  window.addEventListener('visu:session-expired', onSessionExpired)
  window.addEventListener('visu:unauthorized', onUnauthorized)
})
onUnmounted(() => {
  loadGeneration++  // ein noch wartender Lauf gehört zu einer Seite, die nicht mehr offen ist
  window.removeEventListener('visu:session-expired', onSessionExpired)
  window.removeEventListener('visu:unauthorized', onUnauthorized)
  clearWriteContext()
})
watch(() => props.id, load)

// Der Baum kann sich unter der offenen Seite ändern — die Token-Erneuerung holt
// ihn neu, und die autorisierte Sicht kann Knoten hinzufügen wie entfernen.
watch([() => props.id, node], ([id, found], [previousId, previous]) => {
  // Ein Seitenwechsel lädt bereits über den `props.id`-Watcher; sein
  // Knotenwechsel ist keine Änderung am Baum.
  if (id !== previousId) return

  // Kaltstart mit abgelaufenem Access-Token: das Backend liefert dafür keine
  // 401, sondern eine anonym gefilterte Sicht, in der ein privater Knoten
  // fehlt — die Seite landet im Fehlerzustand oder als leere Übersicht. Sobald
  // die Erneuerung den Baum neu geholt hat und der Knoten auftaucht, den
  // Ladevorgang wiederholen; er lief bisher gegen einen unbekannten Knoten.
  if (found && !previous) {
    if (loadRunning) nodeAppearedWhileLoading = true
    else load()
    return
  }

  // Umgekehrter Fall: die Erneuerung hat den Baum neu geholt und der Knoten
  // fehlt jetzt darin — die Berechtigung für diese Seite wurde entzogen. Ohne
  // Umleitung bliebe der Viewer als leere LOCATION-Hülle auf /:id stehen,
  // deren neu verbundener WebSocket abgewiesen wird.
  if (previous && !found) router.push({ name: 'tree' })
})

// Grid-Geometrie — feste Pixel-Werte → 1:1 identisch mit Editor (WYSIWYG)
const COLS   = computed(() => visuStore.pageConfig?.grid_cols       ?? 12)
const ROW_H  = computed(() => visuStore.pageConfig?.grid_row_height ?? 80)
const CELL_W = computed(() => visuStore.pageConfig?.grid_cell_width ?? 80)

const viewerBackgroundStyle = computed(() => {
  const parsed = parseBackgroundPresentation(visuStore.pageConfig?.background)
  if (parsed.kind === 'none') return {}

  const image = parsed.kind === 'catalog' && parsed.catalogName
    ? `url(${bgApi.publicUrl(parsed.catalogName)})`
    : (/^url\(/i.test(parsed.raw ?? '') ? (parsed.raw as string) : `url(${parsed.raw})`)

  return {
    backgroundImage: image,
    backgroundPosition: cssBackgroundPosition(parsed.position),
    backgroundRepeat: cssBackgroundRepeat(parsed.fit),
    backgroundSize: cssBackgroundSize(parsed.fit),
  }
})

function gridStyle(w: WidgetInstance) {
  return {
    gridColumn: `${w.x + 1} / span ${w.w}`,
    gridRow:    `${w.y + 1} / span ${w.h}`,
    height:     `${w.h * ROW_H.value}px`,
  }
}

function widgetChrome(w: WidgetInstance): string {
  const v = w.config?.chrome_variant
  if (v === 'flat')    return 'overflow-hidden'
  if (v === 'outline') return 'rounded-xl border border-gray-300 dark:border-gray-600 overflow-hidden'
  return 'bg-gray-100 dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 overflow-hidden'
}
</script>

<template>
  <div class="min-h-screen bg-white dark:bg-gray-950 text-gray-900 dark:text-gray-100 flex flex-col">
    <!-- Header -->
    <header v-if="!embedded" class="border-b border-gray-200 dark:border-gray-800 px-6 py-3 flex items-center justify-between gap-4 flex-shrink-0 bg-gray-50 dark:bg-gray-900">
      <Breadcrumb />
      <div class="flex items-center gap-2">
        <button
          v-if="visuStore.isAdmin && isPage"
          class="text-xs text-gray-400 dark:text-gray-500 hover:text-blue-500 dark:hover:text-blue-400 transition-colors px-2 py-1 rounded"
          @click="router.push({ name: 'editor', params: { id } })"
        >✏️ {{ $t('common.edit') }}</button>
        <button
          v-if="visuStore.isAdmin"
          class="text-xs text-gray-400 dark:text-gray-500 hover:text-blue-500 dark:hover:text-blue-400 transition-colors px-2 py-1 rounded"
          @click="router.push({ name: 'manage' })"
        >🗂 {{ $t('tree.manage') }}</button>
        <!-- Hell/Dunkel-Umschalter -->
        <button
          class="text-xs text-gray-400 dark:text-gray-500 hover:text-gray-700 dark:hover:text-gray-200 transition-colors px-2 py-1 rounded"
          :title="theme.isDark ? $t('common.darkMode') : $t('common.lightMode')"
          @click="theme.toggle()"
        >{{ theme.isDark ? '☀️' : '🌙' }}</button>
        <AuthButton />
      </div>
    </header>

    <!-- Loading -->
    <div v-if="loading" class="flex-1 flex items-center justify-center text-gray-400 dark:text-gray-500">
      {{ $t('common.loading') }}
    </div>

    <!-- Error -->
    <div v-else-if="error" class="flex-1 flex items-center justify-center text-red-500 dark:text-red-400">
      {{ error }}
    </div>

    <!-- LOCATION → Auto-Übersicht -->
    <main v-else-if="!isPage" class="flex-1 max-w-5xl mx-auto w-full px-6 py-8">
      <h1 class="text-xl font-semibold mb-6">{{ node?.name }}</h1>
      <NodeOverview :node-id="id" />
    </main>

    <!-- PAGE → Widget-Grid (feste Pixelbreite = Editor WYSIWYG) -->
    <main v-else class="flex-1 p-4 overflow-auto" :style="viewerBackgroundStyle">
      <div
        class="grid mx-auto"
        :style="{
          gridTemplateColumns: `repeat(${COLS}, ${CELL_W}px)`,
          gridAutoRows: `${ROW_H}px`,
          width: `${COLS * CELL_W}px`,
        }"
      >
        <div
          v-for="w in widgets"
          :key="w.id"
          :class="widgetChrome(w)"
          :style="gridStyle(w)"
          :data-dp="w.datapoint_id"
          :data-widget-id="w.id"
        >
          <component
            :is="WidgetRegistry.get(w.type)?.component"
            v-if="WidgetRegistry.get(w.type)"
            :config="w.config"
            :datapoint-id="w.datapoint_id"
            :value="w.datapoint_id ? dpStore.getValue(w.datapoint_id) : null"
            :status-value="w.status_datapoint_id ? dpStore.getValue(w.status_datapoint_id) : null"
            :editor-mode="false"
            :readonly="isReadOnly"
            :h="w.h"
            v-bind="pageContextFor(w)"
          />
          <MissingWidget v-else :widget-type="w.type" />
        </div>
      </div>
    </main>
  </div>
</template>
