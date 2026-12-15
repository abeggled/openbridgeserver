<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, watch } from 'vue'
import { getJwt } from '@/api/client'
import { AUTH_TOKEN_REFRESHED_EVENT } from '@/utils/authEvents'
import { usePageNavigation } from '@/composables/usePageNavigation'
import { useVisuStore } from '@/stores/visu'
import type { DataPointValue } from '@/types'
import type { PlayerMode } from './go2rtcPlayer'
import { resolveTarget, snapshotUrl as buildStreamSnapshotUrl } from './streamSource'
import { useGo2rtcStream } from './useGo2rtcStream'
import { startHls, type HlsSession } from './hlsPlayer'

const props = defineProps<{
  config: Record<string, unknown>
  datapointId: string | null
  value: DataPointValue | null
  statusValue: DataPointValue | null
  editorMode: boolean
  pageId?: string | null
  sessionToken?: string | null
  /** Widget-ID auf der Seite, bei einem Mini-Widget zuerst die des Grundrisses. */
  widgetPath?: string[]
}>()

type AuthType = 'none' | 'basic' | 'apikey'

function normalizeAuthType(raw: unknown): AuthType {
  if (typeof raw !== 'string') return 'none'
  const v = raw.trim().toLowerCase().replace(/[^a-z0-9]+/g, '')
  if (v === 'basic' || v.startsWith('basicauth')) return 'basic'
  if (v === 'apikey' || v.startsWith('apikey')) return 'apikey'
  return 'none'
}

const label           = computed(() => (props.config.label           as string) ?? '')
const url             = computed(() => (props.config.url             as string) ?? '')
const streamType      = computed(() => (props.config.streamType      as string) ?? 'mjpeg')
const authType        = computed(() => normalizeAuthType(props.config.authType))
const username        = computed(() => (props.config.username        as string) ?? '')
const password        = computed(() => (props.config.password        as string) ?? '')
const apiKeyParam     = computed(() => (props.config.apiKeyParam     as string) ?? 'token')
const apiKeyValue     = computed(() => (props.config.apiKeyValue     as string) ?? '')
const refreshInterval = computed(() => (props.config.refreshInterval as number) ?? 5)
const aspectRatio     = computed(() => (props.config.aspectRatio     as string) ?? '16/9')
const objectFit       = computed(() => (props.config.objectFit       as string) ?? 'contain')
const useProxy        = computed(() => (props.config.useProxy        as boolean) ?? false)

// Zugangsdaten bleiben auf dem Server (#1504): Nicht-Admins bekommen sie nur
// geschwärzt, und der Proxy liest sie selbst aus der gespeicherten Seite.
// Sobald welche gesetzt sind, läuft das Bild deshalb immer über den Proxy.
const hasCredentials = computed(() =>
  (authType.value === 'basic' && !!username.value) ||
  (authType.value === 'apikey' && !!apiKeyParam.value && !!apiKeyValue.value),
)
const viaProxy = computed(() => useProxy.value || hasCredentials.value)
// HLS über den Proxy spielt nicht (nur die Playlist läuft durch, nicht die Segmente).
const hlsWithCredentials = computed(() => streamType.value === 'hls' && hasCredentials.value)

// ── Antippen: Seite öffnen oder zurück ──────────────────────────────────────
// 'navigate' öffnet targetNodeId; 'back' springt zur zuvor besuchten Seite und
// nimmt targetNodeId nur, wenn es keinen Verlauf gibt.
type ClickAction = 'none' | 'navigate' | 'back'
const clickAction = computed((): ClickAction => {
  const v = props.config.clickAction
  return v === 'navigate' || v === 'back' ? v : 'none'
})
const { navigate, hasDestination } = usePageNavigation({
  targetId:    () => (clickAction.value === 'none' ? '' : (props.config.targetNodeId as string | undefined) ?? ''),
  historyBack: () => clickAction.value === 'back',
  editorMode:  () => props.editorMode,
})
const clickable = computed(() => !props.editorMode && hasDestination.value)

// Der JWT steckt als Query-Parameter in der Proxy-URL. Nach einem Token-Refresh
// muss die URL neu gebaut werden, sonst zieht ein Reconnect des Streams noch den
// abgelaufenen Token (Issue #1160). Endet die Sitzung endgültig, gilt dasselbe
// umgekehrt: der Parameter muss verschwinden, sonst laufen Schnappschüsse und
// ein bereits offener MJPEG-Stream mit dem Token der beendeten Anmeldung
// weiter, während die Anzeige „abgemeldet" meldet.
const jwt = ref(getJwt() ?? '')
function syncJwt() { jwt.value = getJwt() ?? '' }
onMounted(() => {
  window.addEventListener(AUTH_TOKEN_REFRESHED_EVENT, syncJwt)
  window.addEventListener('visu:unauthorized', syncJwt)
})
onUnmounted(() => {
  window.removeEventListener(AUTH_TOKEN_REFRESHED_EVENT, syncJwt)
  window.removeEventListener('visu:unauthorized', syncJwt)
})

const visuStore = useVisuStore()

/** Baut die finale Stream-URL — direkt oder über den Backend-Proxy */
const streamUrl = computed(() => {
  if (!url.value) return ''
  const base = url.value.trim()

  if (viaProxy.value) {
    // Proxy-URL: /api/v1/camera/proxy?url=...&_token=...
    const p = new URLSearchParams({ url: base })
    if (jwt.value) p.set('_token', jwt.value)
    if (props.pageId) p.set('page_id', props.pageId)
    // Mehrere Widgets können dieselbe URL mit verschiedenen Zugangsdaten nutzen;
    // der Proxy wählt die Konfiguration deshalb über die Widget-ID (#1504).
    for (const id of props.widgetPath ?? []) p.append('widget_id', id)
    if (props.sessionToken) p.set('session_token', props.sessionToken)
    // Nur die Editor-Vorschau eines Admins schickt Zugangsdaten mit: sie sind dort
    // womöglich noch nicht gespeichert. Im Viewer und im Editor eines delegierten
    // Seiten-Bearbeiters liest der Proxy sie selbst aus der gespeicherten Seite;
    // die Entwurfs-Route ist Admins vorbehalten (#1504).
    if (props.editorMode && visuStore.isAdmin) {
      p.set('editor_preview', '1')
      if (authType.value === 'basic' && username.value) {
        p.set('username', username.value)
        p.set('password', password.value)
      } else if (authType.value === 'apikey' && hasCredentials.value) {
        p.set('apikey_param', apiKeyParam.value)
        p.set('apikey_value', apiKeyValue.value)
      }
    }
    return `/api/v1/camera/proxy?${p.toString()}`
  }

  return base
})

// ── Snapshot-Refresh ────────────────────────────────────────────────────────
const cacheBuster = ref(Date.now())
let refreshTimer: ReturnType<typeof setInterval> | null = null

function startRefresh() {
  stopRefresh()
  if (streamType.value !== 'snapshot' || props.editorMode) return
  const ms = Math.max(1, refreshInterval.value) * 1000
  refreshTimer = setInterval(() => { cacheBuster.value = Date.now() }, ms)
}

function stopRefresh() {
  if (refreshTimer !== null) { clearInterval(refreshTimer); refreshTimer = null }
}

const snapshotUrl = computed(() => {
  if (!streamUrl.value) return ''
  try {
    const u = new URL(streamUrl.value)
    u.searchParams.set('_t', String(cacheBuster.value))
    return u.toString()
  } catch {
    const sep = streamUrl.value.includes('?') ? '&' : '?'
    return streamUrl.value + sep + '_t=' + cacheBuster.value
  }
})

onMounted(startRefresh)
onUnmounted(stopRefresh)
watch([streamType, refreshInterval], startRefresh)

// ── Reload-Mechanismus ──────────────────────────────────────────────────────
// Statt den Stream zu ersetzen wird nur ein nicht-blockierendes Overlay gezeigt.
// Bei Fehler: nach 10 s automatisch neu laden (MJPEG-Streams können kurz unterbrechen).
const hasError  = ref(false)
const reloadKey = ref(0)  // Ändert sich → img/video neu gerendert
let retryTimer: ReturnType<typeof setTimeout> | null = null

function clearRetry() {
  if (retryTimer !== null) { clearTimeout(retryTimer); retryTimer = null }
}

function onStreamError() {
  hasError.value = true
  clearRetry()
  retryTimer = setTimeout(() => reload(), 10_000)
}

function onStreamLoad() {
  hasError.value = false
  clearRetry()
}

function reload() {
  clearRetry()
  hasError.value = false
  cacheBuster.value = Date.now()
  reloadKey.value++
}

onUnmounted(clearRetry)
watch(streamUrl, () => { hasError.value = false; clearRetry(); reloadKey.value++ })

// ── HLS (#1480) ─────────────────────────────────────────────────────────────
// hls.js bzw. natives HLS hängt am jeweiligen <video>. Ein Reload oder eine neue
// URL erzeugt über reloadKey ein neues Element; der Watcher räumt dann die alte
// Sitzung ab und startet auf dem neuen Element.
const hlsVideoEl = ref<HTMLVideoElement | null>(null)
let hlsSession: HlsSession | null = null

function stopHls() {
  hlsSession?.destroy()
  hlsSession = null
}

watch([hlsVideoEl, streamUrl], ([el, src]) => {
  stopHls()
  if (el) hlsSession = startHls(el, src, onStreamError)
}, { flush: 'post' })
onUnmounted(stopHls)

// ── Seitenverhältnis ────────────────────────────────────────────────────────
const containerStyle = computed((): Record<string, string> => {
  const fit = objectFit.value
  if (aspectRatio.value === 'free') return { objectFit: fit }
  return { aspectRatio: aspectRatio.value, objectFit: fit }
})

// Aktuell verwendete Src
const imgSrc = computed(() =>
  streamType.value === 'snapshot' ? snapshotUrl.value : streamUrl.value
)

// ── Kamera-Server (go2rtc / Frigate, #1479) ─────────────────────────────────
// WebRTC mit Rückfall auf MSE; bis der Stream spielt (oder wenn er ausfällt) steht
// ein Snapshot da. Im Editor nur der Snapshot — kein Live-Stream beim Bearbeiten.
const STREAM_SNAPSHOT_REFRESH_MS = 10_000
const STREAM_SNAPSHOT_HEIGHT = 480

const isStream         = computed(() => props.config.source === 'go2rtc')
const streamInstanceId = computed(() => (props.config.streamInstanceId as string) ?? '')
const tileSrc          = computed(() => (props.config.tileSrc as string) ?? '')
const fullscreenSrc    = computed(() => (props.config.fullscreenSrc as string) || tileSrc.value)
const streamModes      = computed<PlayerMode[]>(() => props.config.preferMode === 'mse' ? ['mse'] : ['webrtc', 'mse'])
const configured       = computed(() => isStream.value ? !!(streamInstanceId.value && tileSrc.value) : !!url.value)

const rootEl       = ref<HTMLElement | null>(null)
const videoEl      = ref<HTMLVideoElement | null>(null)
const isFullscreen = ref(false)
const muted        = ref(true)
const activeSrc    = computed(() => isFullscreen.value ? fullscreenSrc.value : tileSrc.value)
const streamScope  = computed(() => ({ pageId: props.pageId, sessionToken: props.sessionToken, editorPreview: props.editorMode }))

const stream = useGo2rtcStream({
  container: rootEl,
  video: videoEl,
  active: computed(() => isStream.value && configured.value && !props.editorMode),
  src: activeSrc,
  modes: streamModes,
  authKey: jwt,
  resolve: (mode, src) => resolveTarget(mode, streamInstanceId.value, src, streamScope.value, jwt.value),
})

const streamSnapshotTick = ref(Date.now())
const streamSnapshotFailed = ref(false)
let streamSnapshotTimer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  streamSnapshotTimer = setInterval(() => {
    if (isStream.value && !stream.playing.value) streamSnapshotTick.value = Date.now()
  }, STREAM_SNAPSHOT_REFRESH_MS)
})
onUnmounted(() => clearInterval(streamSnapshotTimer))
const streamSnapshotSrc = computed(() =>
  isStream.value && configured.value
    ? buildStreamSnapshotUrl(streamInstanceId.value, activeSrc.value, streamScope.value, jwt.value, STREAM_SNAPSHOT_HEIGHT, streamSnapshotTick.value)
    : '',
)
watch(streamSnapshotSrc, () => { streamSnapshotFailed.value = false })

function toggleMute() {
  muted.value = !muted.value
}

async function toggleFullscreen() {
  const el = rootEl.value
  if (!el) return
  if (document.fullscreenElement) {
    await document.exitFullscreen().catch(() => {})
    return
  }
  if (typeof el.requestFullscreen === 'function') {
    await el.requestFullscreen().catch(() => {})
    return
  }
  // iPhone: kein Element-Vollbild, nur das native Vollbild des Videos.
  const video = videoEl.value as (HTMLVideoElement & { webkitEnterFullscreen?: () => void }) | null
  video?.webkitEnterFullscreen?.()
}

function onFullscreenChange() {
  isFullscreen.value = !!rootEl.value && document.fullscreenElement === rootEl.value
}
onMounted(() => document.addEventListener('fullscreenchange', onFullscreenChange))
onUnmounted(() => document.removeEventListener('fullscreenchange', onFullscreenChange))
</script>

<template>
  <div
    class="h-full w-full flex flex-col overflow-hidden bg-black rounded relative"
    :class="clickable ? 'cursor-pointer' : ''"
    ref="rootEl"
    data-testid="kamera-widget"
    @click="navigate"
  >

    <!-- Label -->
    <div
      v-if="label"
      class="shrink-0 px-2 py-1 text-xs text-gray-300 bg-gray-900/80 truncate z-10"
    >
      {{ label }}
    </div>

    <!-- Editor-Platzhalter (kein URL konfiguriert) -->
    <div
      v-if="editorMode && !configured"
      class="flex-1 flex flex-col items-center justify-center text-gray-500 gap-2"
    >
      <span class="text-4xl">📷</span>
      <span class="text-xs">{{ $t('widgets.kamera.configureUrl') }}</span>
    </div>

    <!-- Kein URL im Live-Modus -->
    <div
      v-else-if="!configured"
      class="flex-1 flex items-center justify-center text-gray-600 text-xs"
    >
      {{ $t('widgets.kamera.noUrlConfigured') }}
    </div>

    <!-- Kamera-Server (go2rtc / Frigate): WebRTC → MSE, Snapshot als Platzhalter -->
    <div
      v-else-if="isStream"
      class="flex-1 relative flex items-center justify-center overflow-hidden"
      data-testid="kamera-stream"
      :data-mode="stream.mode.value ?? ''"
    >
      <img
        v-if="!stream.playing.value && streamSnapshotSrc && !streamSnapshotFailed"
        :src="streamSnapshotSrc"
        :style="containerStyle"
        class="max-h-full max-w-full"
        :alt="$t('widgets.kamera.title')"
        data-testid="kamera-stream-snapshot"
        @error="streamSnapshotFailed = true"
      />
      <video
        v-show="stream.playing.value"
        ref="videoEl"
        :style="containerStyle"
        class="max-h-full max-w-full"
        :muted="muted"
        autoplay
        playsinline
        data-testid="kamera-stream-video"
      />
      <span
        v-if="stream.failed.value && !editorMode"
        class="absolute left-1 bottom-1 px-1.5 py-0.5 rounded bg-black/60 text-[10px] text-gray-300"
        data-testid="kamera-stream-offline"
      >
        {{ $t('widgets.kamera.liveUnavailable') }}
      </span>
      <div v-if="!editorMode" class="absolute right-1 bottom-1 flex gap-1 z-10">
        <button
          v-if="stream.hasAudio.value"
          class="px-1.5 py-0.5 rounded bg-black/60 hover:bg-black/80 text-xs"
          :title="muted ? $t('widgets.kamera.unmute') : $t('widgets.kamera.mute')"
          data-testid="kamera-stream-mute"
          @click.stop="toggleMute"
        >
          {{ muted ? '🔇' : '🔊' }}
        </button>
        <button
          class="px-1.5 py-0.5 rounded bg-black/60 hover:bg-black/80 text-xs text-gray-200"
          :title="isFullscreen ? $t('widgets.kamera.exitFullscreen') : $t('widgets.kamera.fullscreen')"
          data-testid="kamera-stream-fullscreen"
          @click.stop="toggleFullscreen"
        >
          {{ isFullscreen ? '🗗' : '⛶' }}
        </button>
      </div>
    </div>

    <!-- MJPEG / Snapshot -->
    <div
      v-else-if="streamType === 'mjpeg' || streamType === 'snapshot'"
      class="flex-1 flex items-center justify-center overflow-hidden"
    >
      <img
        :key="reloadKey"
        :src="imgSrc"
        :style="containerStyle"
        class="max-h-full max-w-full"
        :alt="$t('widgets.kamera.title')"
        @error="onStreamError"
        @load="onStreamLoad"
      />
    </div>

    <!-- HLS mit Zugangsdaten: geht nur über den Proxy, und der kann kein HLS (#1504) -->
    <div
      v-else-if="hlsWithCredentials"
      class="flex-1 flex items-center justify-center text-center text-xs text-amber-400 px-4"
      data-testid="kamera-hls-credentials"
    >
      {{ $t('widgets.kamera.hlsCredentialsUnsupported') }}
    </div>

    <!-- HLS: hls.js oder nativ (hlsPlayer.ts) -->
    <div
      v-else-if="streamType === 'hls'"
      class="flex-1 flex items-center justify-center overflow-hidden"
    >
      <video
        :key="reloadKey"
        ref="hlsVideoEl"
        :style="containerStyle"
        class="max-h-full max-w-full"
        autoplay
        muted
        playsinline
        @error="onStreamError"
        @loadeddata="onStreamLoad"
      />
    </div>

    <!-- Fehler-Overlay (nicht-blockierend: liegt über dem Stream, ersetzt ihn nicht) -->
    <div
      v-if="hasError && url && !isStream"
      class="absolute inset-0 flex flex-col items-center justify-center bg-black/70 gap-2 z-20"
    >
      <span class="text-2xl">⚠️</span>
      <span class="text-xs text-red-400 text-center px-4">{{ $t('widgets.kamera.streamUnavailable') }}</span>
      <span class="text-xs text-gray-500 text-center px-4">{{ $t('widgets.kamera.autoRetry') }}</span>
      <button
        class="mt-1 px-3 py-1 rounded bg-gray-700 hover:bg-gray-600 text-xs text-gray-200 transition-colors"
        data-testid="kamera-reload"
        @click.stop="reload"
      >
        {{ $t('widgets.kamera.reloadNow') }}
      </button>
    </div>

  </div>
</template>
