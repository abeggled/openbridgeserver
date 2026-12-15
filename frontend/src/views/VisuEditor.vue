<script setup lang="ts">
/**
 * VisuEditor — Vollständiger grafischer Drag & Drop Grid-Editor
 *
 * Features:
 * - Echte Widget-Vorschauen (editorMode=true)
 * - Drag to move (Snap to Grid)
 * - Resize Handle unten-rechts (Snap to Grid)
 * - Click to select, Delete-Taste zum Löschen
 * - DataPoint-Suche im Config-Panel
 * - Optionaler Status-Datenpunkt für schreibende Widgets
 * - Grid-Linien als visuelle Orientierung
 * - Keine externe Grid-Bibliothek (pure Vue + CSS)
 */
import {
  computed, onMounted, onUnmounted, ref, shallowRef, watch,
} from 'vue'
import { useI18n } from 'vue-i18n'

/** UUID-Generator mit Fallback für non-HTTPS Umgebungen */
function newId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = Math.random() * 16 | 0
    return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16)
  })
}
import { useRouter } from 'vue-router'
import { useVisuStore } from '@/stores/visu'
import { useThemeStore } from '@/stores/theme'
import { WidgetRegistry } from '@/widgets/registry'
import MissingWidget from '@/widgets/MissingWidget.vue'
import DataPointPicker from '@/components/DataPointPicker.vue'
import Breadcrumb from '@/components/Breadcrumb.vue'
import AuthButton from '@/components/AuthButton.vue'
import { datapoints as dpApi, getSessionToken, visuBackgrounds as bgApi } from '@/api/client'
import { useLocalizedText } from '@/composables/useLocalizedText'
import { useVisuBackgrounds } from '@/composables/useVisuBackgrounds'
import { useResizablePanel } from '@/composables/useResizablePanel'
import {
  cssBackgroundPosition,
  cssBackgroundRepeat,
  cssBackgroundSize,
  parseBackgroundPresentation,
  serializeCatalogBackground,
  type BackgroundFitMode,
  type BackgroundPositionMode,
} from '@/utils/backgroundPresentation'
import { getAutoContrastText } from '@/utils/colorContrast'
import type { PageConfig, WidgetInstance } from '@/types'
import { widgetPathProps } from '@/widgets/widgetPath'
import { rectFromPoints, widgetsInRect, computeGroupMove } from '@/utils/multiSelect'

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

// ── Props / Router / Store ────────────────────────────────────────────────────
const { t } = useI18n()
const { locale, widgetLabel } = useLocalizedText()
const props = defineProps<{ id: string }>()
const router = useRouter()
const store = useVisuStore()
const theme = useThemeStore()
const { width: configPanelWidth, isResizing: isResizingConfigPanel, startResize: startConfigPanelResize } =
  useResizablePanel({ storageKey: 'obs.visu.configPanelWidth', defaultWidth: 288, min: 260, max: 800 })

// ── State ─────────────────────────────────────────────────────────────────────
const isNew   = computed(() => props.id === 'new')
const newPageName = ref('')

const loading = ref(true)
const saving  = ref(false)
const error   = ref('')

const config = ref<PageConfig>({
  grid_cols: 12, grid_row_height: 80, grid_cell_width: 80, background: null, widgets: [],
})

// Multiselect (issue #1036): `selectedIds` is the source of truth; `selectedId`
// mirrors it as "the one selected widget, or null" so existing single-widget
// code paths (config panel, insertWidget, etc.) keep working unchanged.
const selectedIds = ref<Set<string>>(new Set())
const selectedId = computed<string | null>({
  get: () => (selectedIds.value.size === 1 ? [...selectedIds.value][0]! : null),
  set: (id) => { selectedIds.value = id ? new Set([id]) : new Set() },
})
const selectedWidget = computed(() =>
  config.value.widgets.find(w => w.id === selectedId.value) ?? null,
)
const selectedDef = computed(() =>
  selectedWidget.value ? WidgetRegistry.get(selectedWidget.value.type) : null,
)

function toggleSelected(id: string) {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

function withWidgetDefaults(type: string, raw: unknown): Record<string, unknown> {
  const def = WidgetRegistry.get(type)
  const base = def?.defaultConfig ? structuredClone(def.defaultConfig) as Record<string, unknown> : {}
  const overrides = raw && typeof raw === 'object' && !Array.isArray(raw)
    ? raw as Record<string, unknown>
    : {}
  return { ...base, ...overrides }
}

const showPaletteMobile = ref(false)
const showConfigMobile = ref(false)

function resolveAccessNode(nodeId: string): { definingId: string } {
  let cur = store.getNode(nodeId)
  while (cur) {
    if (cur.access !== null) return { definingId: cur.id }
    cur = cur.parent_id ? store.getNode(cur.parent_id) : undefined
  }
  return { definingId: nodeId }
}

const editorPageSessionToken = computed(() => {
  if (isNew.value) return null
  return getSessionToken(resolveAccessNode(props.id).definingId)
})

// ── Datenpunkt-Validierung ────────────────────────────────────────────────────
const brokenDpIds = ref<Set<string>>(new Set())
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function collectWidgetDpIds(w: WidgetInstance): string[] {
  const ids = new Set<string>()
  const def = WidgetRegistry.get(w.type)
  if (!def?.noDatapoint && w.datapoint_id) ids.add(w.datapoint_id)
  if (w.status_datapoint_id) ids.add(w.status_datapoint_id)
  if (def?.getExtraDatapointIds) {
    for (const id of def.getExtraDatapointIds(w.config ?? {})) ids.add(id)
  } else {
    for (const val of Object.values(w.config ?? {})) {
      if (typeof val === 'string' && UUID_RE.test(val)) ids.add(val)
    }
  }
  return [...ids]
}

async function validateDatapointRefs() {
  const allIds = new Set<string>()
  for (const w of config.value.widgets) {
    for (const id of collectWidgetDpIds(w)) allIds.add(id)
  }
  const broken = new Set<string>()
  await Promise.allSettled(
    [...allIds].map(async (id) => {
      try { await dpApi.get(id) } catch { broken.add(id) }
    })
  )
  brokenDpIds.value = broken
}

function widgetHasError(w: WidgetInstance): boolean {
  return collectWidgetDpIds(w).some(id => brokenDpIds.value.has(id))
}

// ── Palette: alphabetisch sortierte Widgets ───────────────────────────────────
const sortedWidgets = computed(() =>
  WidgetRegistry.all().slice().sort((a, b) =>
    widgetLabel(a.label).localeCompare(widgetLabel(b.label), locale.value, { sensitivity: 'base' })
  )
)

// ── Palette Drag & Drop: Widget aus Palette auf Canvas ziehen ─────────────────
const canvasRef = ref<HTMLElement | null>(null)
const paletteDragType = ref<string | null>(null)
const paletteDropPreview = ref<{ x: number; y: number } | null>(null)

function onPaletteDragStart(e: DragEvent, type: string) {
  paletteDragType.value = type
  e.dataTransfer!.setData('text/plain', type)
  e.dataTransfer!.effectAllowed = 'copy'
}

function onCanvasDragOver(e: DragEvent) {
  if (!paletteDragType.value) return
  e.preventDefault()
  e.dataTransfer!.dropEffect = 'copy'
  const pos = canvasGridPos(e)
  if (pos) paletteDropPreview.value = pos
}

function onCanvasDragLeave() {
  paletteDropPreview.value = null
}

function onCanvasDrop(e: DragEvent) {
  e.preventDefault()
  const type = e.dataTransfer?.getData('text/plain') || paletteDragType.value
  paletteDropPreview.value = null
  paletteDragType.value = null
  if (!type) return
  const def = WidgetRegistry.get(type)
  if (!def) return
  const pos = canvasGridPos(e)
  if (!pos) return
  insertWidgetAt(type, Math.max(0, Math.min(pos.x, COLS.value - def.defaultW)), Math.max(0, pos.y))
}

function onPaletteDragEnd() {
  paletteDragType.value = null
  paletteDropPreview.value = null
}

/** Liefert die Grid-Koordinaten (x/y in Zellen) einer DragEvent-Position.
 *  getBoundingClientRect() liefert bereits viewport-relative Koordinaten;
 *  ein zusätzliches scrollLeft/scrollTop würde den Scroll-Offset doppelt zählen.
 */
function canvasGridPos(e: DragEvent): { x: number; y: number } | null {
  if (!canvasRef.value) return null
  const rect = canvasRef.value.getBoundingClientRect()
  const rawX = e.clientX - rect.left
  const rawY = e.clientY - rect.top
  return {
    x: Math.max(0, Math.floor(rawX / CELL_W.value)),
    y: Math.max(0, Math.floor(rawY / CELL_H.value)),
  }
}

// ── Canvas ────────────────────────────────────────────────────────────────────
const COLS   = computed(() => config.value.grid_cols)
const CELL_H = computed(() => config.value.grid_row_height)
// Feste Zellbreite in Pixeln — identisch mit Viewer (WYSIWYG)
const CELL_W = computed(() => config.value.grid_cell_width ?? 80)

// Canvas-Breite = COLS × CELL_W (feste Pixelgrösse, kein relativer Stretch)
const canvasGridWidth = computed(() => COLS.value * CELL_W.value)

// Canvas-Höhe: höchstes Widget + 8 leere Zeilen
const dynamicCanvasHeight = computed(() => {
  const maxRow = config.value.widgets.reduce((m, w) => Math.max(m, w.y + w.h), 0)
  return (maxRow + 8) * CELL_H.value
})

// Während Drag/Resize die Höhe einfrieren, damit Background-Scaling nicht mitschwimmt.
const frozenCanvasHeight = ref<number | null>(null)
const canvasHeight = computed(() => frozenCanvasHeight.value ?? dynamicCanvasHeight.value)

// Grid-Layer separat halten, damit Background-Image sauber skaliert werden kann.
const gridLayerX = computed(() => {
  const cw = CELL_W.value
  const lineColor = theme.isDark ? '#1f2937' : '#e5e7eb'
  return `repeating-linear-gradient(to right, ${lineColor} 0, ${lineColor} 1px, transparent 1px, transparent ${cw}px)`
})

const gridLayerY = computed(() => {
  const ch = CELL_H.value
  const lineColor = theme.isDark ? '#1f2937' : '#e5e7eb'
  return `repeating-linear-gradient(to bottom, ${lineColor} 0, ${lineColor} 1px, transparent 1px, transparent ${ch}px)`
})

const {
  items: backgroundItems,
  loading: backgroundsLoading,
  error: backgroundsError,
  loadList: loadBackgrounds,
  upload: uploadBackgrounds,
  remove: removeBackground,
} = useVisuBackgrounds()
const backgroundSearch = ref('')
const backgroundUploadError = ref('')
const uploadingBackground = ref(false)
const backgroundFileInput = ref<HTMLInputElement | null>(null)

const parsedBackground = computed(() => parseBackgroundPresentation(config.value.background))
const selectedBackgroundName = computed(() => parsedBackground.value.catalogName ?? '')
const backgroundFit = ref<BackgroundFitMode>('cover')
const backgroundPosition = ref<BackgroundPositionMode>('center')
const backgroundFitOptions: BackgroundFitMode[] = ['cover', 'contain', 'width', 'height', 'stretch', 'tile']
const backgroundPositionOptions: BackgroundPositionMode[] = [
  'center', 'top', 'bottom', 'left', 'right', 'top-left', 'top-right', 'bottom-left', 'bottom-right',
]
const SELECTED_BG_TILE_COLOR = '#3b82f6'

watch(
  parsedBackground,
  (bg) => {
    backgroundFit.value = bg.fit
    backgroundPosition.value = bg.position
  },
  { immediate: true },
)

const filteredBackgrounds = computed(() => {
  const q = backgroundSearch.value.trim().toLowerCase()
  if (!q) return backgroundItems.value
  return backgroundItems.value.filter((b) => b.name.toLowerCase().includes(q))
})

const canvasImageLayer = computed(() => {
  if (parsedBackground.value.kind === 'none') return ''
  if (parsedBackground.value.kind === 'catalog' && parsedBackground.value.catalogName) {
    return `url(${bgApi.publicUrl(parsedBackground.value.catalogName)})`
  }
  if (!parsedBackground.value.raw) return ''
  return /^url\(/i.test(parsedBackground.value.raw) ? parsedBackground.value.raw : `url(${parsedBackground.value.raw})`
})

const canvasStyle = computed(() => {
  const gridSize = `${CELL_W.value}px ${CELL_H.value}px`
  if (!canvasImageLayer.value) {
    return {
      backgroundImage: `${gridLayerX.value}, ${gridLayerY.value}`,
      backgroundSize: `${gridSize}, ${gridSize}`,
      backgroundPosition: '0 0, 0 0',
      backgroundRepeat: 'repeat, repeat',
    }
  }

  return {
    backgroundImage: `${canvasImageLayer.value}, ${gridLayerX.value}, ${gridLayerY.value}`,
    backgroundSize: `${cssBackgroundSize(backgroundFit.value)}, ${gridSize}, ${gridSize}`,
    backgroundPosition: `${cssBackgroundPosition(backgroundPosition.value)}, 0 0, 0 0`,
    backgroundRepeat: `${cssBackgroundRepeat(backgroundFit.value)}, repeat, repeat`,
  }
})

function applyCatalogBackground(name: string, fit = backgroundFit.value, pos = backgroundPosition.value) {
  config.value.background = serializeCatalogBackground(name, fit, pos)
}

function updateBackgroundPresentation() {
  if (!selectedBackgroundName.value) return
  applyCatalogBackground(selectedBackgroundName.value)
}

function selectBackground(name: string) {
  applyCatalogBackground(name)
}

function clearBackground() {
  config.value.background = null
}

function openBackgroundFilePicker() {
  backgroundFileInput.value?.click()
}

async function onBackgroundFiles(e: Event) {
  const files = (e.target as HTMLInputElement).files
  if (!files || files.length === 0) return
  backgroundUploadError.value = ''
  uploadingBackground.value = true
  try {
    await uploadBackgrounds(files)
  } catch (err: unknown) {
    backgroundUploadError.value = err instanceof Error ? err.message : t('common.saveError')
  } finally {
    uploadingBackground.value = false
    ;(e.target as HTMLInputElement).value = ''
  }
}

async function onDeleteBackground(name: string) {
  if (selectedBackgroundName.value === name) clearBackground()
  await removeBackground(name)
}

function backgroundTileLabelStyle(name: string) {
  if (selectedBackgroundName.value !== name) return {}
  return {
    backgroundColor: SELECTED_BG_TILE_COLOR,
    color: getAutoContrastText(SELECTED_BG_TILE_COLOR),
  }
}

// ── Widget-Positionen ─────────────────────────────────────────────────────────
function widgetStyle(w: WidgetInstance) {
  return {
    left:   `${w.x * CELL_W.value}px`,
    top:    `${w.y * CELL_H.value}px`,
    width:  `${w.w * CELL_W.value}px`,
    height: `${w.h * CELL_H.value}px`,
  }
}

function widgetChrome(w: WidgetInstance): string {
  const v = w.config?.chrome_variant
  if (v === 'flat')    return 'rounded-xl border-2 border-transparent overflow-hidden'
  if (v === 'outline') return 'rounded-xl border border-gray-300 dark:border-gray-600 overflow-hidden'
  return 'bg-gray-100 dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 overflow-hidden'
}

// ── Drag & Resize ─────────────────────────────────────────────────────────────
// 'move' carries every selected widget's start position so the whole
// selection is dragged together (issue #1036); 'resize' always narrows the
// selection to the single widget being resized.
type DragState =
  | {
      type: 'move'
      widgetIds: string[]
      startMX: number; startMY: number
      startPositions: Map<string, { x: number; y: number }>
    }
  | {
      type: 'resize'
      widgetId: string
      startMX: number; startMY: number
      startX: number; startY: number
      startW: number; startH: number
    }
const drag = shallowRef<DragState | null>(null)

function startDrag(e: MouseEvent, w: WidgetInstance) {
  if (e.button !== 0) return
  e.preventDefault()
  if (e.shiftKey || e.ctrlKey || e.metaKey) {
    toggleSelected(w.id)
    return
  }
  if (!selectedIds.value.has(w.id)) selectedIds.value = new Set([w.id])

  const ids = [...selectedIds.value]
  frozenCanvasHeight.value = dynamicCanvasHeight.value
  drag.value = {
    type: 'move',
    widgetIds: ids,
    startMX: e.clientX, startMY: e.clientY,
    startPositions: new Map(
      ids
        .map(id => config.value.widgets.find(x => x.id === id))
        .filter((x): x is WidgetInstance => !!x)
        .map(x => [x.id, { x: x.x, y: x.y }]),
    ),
  }
}

function startResize(e: MouseEvent, w: WidgetInstance) {
  if (e.button !== 0) return
  e.preventDefault()
  e.stopPropagation()
  selectedIds.value = new Set([w.id])
  frozenCanvasHeight.value = dynamicCanvasHeight.value
  drag.value = {
    type: 'resize', widgetId: w.id,
    startMX: e.clientX, startMY: e.clientY,
    startX: w.x, startY: w.y, startW: w.w, startH: w.h,
  }
}

// ── Rahmen-Auswahl (Marquee) auf leerer Canvas-Fläche ─────────────────────────
interface MarqueeState {
  startX: number; startY: number   // px, canvas-relativ
  curX: number;   curY: number
  additive: boolean                 // Shift/Strg beim Start gehalten → Auswahl erweitern statt ersetzen
  baseSelection: Set<string>
}
const marquee = shallowRef<MarqueeState | null>(null)

const marqueeRect = computed(() => {
  if (!marquee.value) return null
  return rectFromPoints(marquee.value.startX, marquee.value.startY, marquee.value.curX, marquee.value.curY)
})

function applyMarqueeSelection() {
  const r = marqueeRect.value
  if (!r || !marquee.value) return
  const hit = widgetsInRect(config.value.widgets, r, CELL_W.value, CELL_H.value)
  selectedIds.value = marquee.value.additive
    ? new Set([...marquee.value.baseSelection, ...hit])
    : hit
}

function onCanvasMouseDown(e: MouseEvent) {
  if (e.button !== 0) return
  if (e.target !== e.currentTarget) return // nur auf leerer Fläche starten, nicht auf einem Widget
  if (!canvasRef.value) return
  const rect = canvasRef.value.getBoundingClientRect()
  const x = e.clientX - rect.left
  const y = e.clientY - rect.top
  const additive = e.shiftKey || e.ctrlKey || e.metaKey
  marquee.value = { startX: x, startY: y, curX: x, curY: y, additive, baseSelection: new Set(selectedIds.value) }
  if (!additive) selectedIds.value = new Set()
}

function onMouseMove(e: MouseEvent) {
  if (marquee.value && canvasRef.value) {
    const rect = canvasRef.value.getBoundingClientRect()
    marquee.value = { ...marquee.value, curX: e.clientX - rect.left, curY: e.clientY - rect.top }
    applyMarqueeSelection()
    return
  }
  const d = drag.value
  if (!d) return

  const dx = Math.round((e.clientX - d.startMX) / CELL_W.value)
  const dy = Math.round((e.clientY - d.startMY) / CELL_H.value)

  if (d.type === 'move') {
    const widthById = new Map(config.value.widgets.map(w => [w.id, w.w]))
    const next = computeGroupMove(d.startPositions, dx, dy, widthById, COLS.value)
    for (const [id, pos] of next) {
      const w = config.value.widgets.find(x => x.id === id)
      if (!w) continue
      w.x = pos.x
      w.y = pos.y
    }
    return
  }

  const w = config.value.widgets.find(x => x.id === d.widgetId)
  if (!w) return
  const def = WidgetRegistry.get(w.type)
  const minW = def?.minW ?? 1
  const minH = def?.minH ?? 1
  w.w = Math.max(minW, Math.min(COLS.value - w.x, d.startW + dx))
  w.h = Math.max(minH, d.startH + dy)
}

function onMouseUp() {
  drag.value = null
  frozenCanvasHeight.value = null
  marquee.value = null
}

// ── Tastatur ──────────────────────────────────────────────────────────────────
function onKeyDown(e: KeyboardEvent) {
  if (selectedIds.value.size === 0) return
  if (e.key === 'Delete' || e.key === 'Backspace') {
    if ((e.target as HTMLElement).tagName === 'INPUT' ||
        (e.target as HTMLElement).tagName === 'TEXTAREA') return
    removeSelected()
  }
  if (e.key === 'Escape') selectedIds.value = new Set()
}

onMounted(() => window.addEventListener('keydown', onKeyDown))
onUnmounted(() => window.removeEventListener('keydown', onKeyDown))

// ── Laden ─────────────────────────────────────────────────────────────────────
onMounted(async () => {
  try {
    if (!isNew.value) {
      if (!store.treeLoaded) await store.loadTree()
      await store.loadBreadcrumb(props.id)
      await store.loadPage(props.id, resolveAccessNode(props.id).definingId)
      if (store.pageConfig) config.value = JSON.parse(JSON.stringify(store.pageConfig))
      // Rückwärtskompatibilität: fehlende Felder nachrüsten
      if (!config.value.grid_cell_width) config.value.grid_cell_width = 80
      for (const w of config.value.widgets) {
        w.status_datapoint_id ??= null
        w.name ??= ''
        w.config = withWidgetDefaults(w.type, w.config)
      }
      // Datenpunkt-Referenzen im Hintergrund validieren (non-blocking)
      validateDatapointRefs()
    }
    await loadBackgrounds()
  } catch (e: unknown) {
    error.value = e instanceof Error ? e.message : t('common.loadError')
  } finally {
    loading.value = false
  }
})

// ── Widget einfügen ───────────────────────────────────────────────────────────

/** Erzeugt eine WidgetInstance mit Standard-Config und fügt sie dem Grid hinzu. */
function createAndAddWidget(type: string, px: number, py: number) {
  const def = WidgetRegistry.get(type)
  if (!def) return
  const w: WidgetInstance = {
    id: newId(),
    name: '',
    type,
    datapoint_id: null,
    status_datapoint_id: null,
    x: px, y: py,
    w: def.defaultW, h: def.defaultH,
    config: { ...def.defaultConfig },
  }
  config.value.widgets.push(w)
  selectedId.value = w.id
}

/**
 * Klick aus Palette: erste freie Position automatisch suchen und Widget einfügen.
 */
function insertWidget(type: string) {
  const def = WidgetRegistry.get(type)
  if (!def) return
  const existingXY = new Set(
    config.value.widgets.flatMap(w =>
      Array.from({ length: w.w * w.h }, (_, i) =>
        `${w.x + (i % w.w)},${w.y + Math.floor(i / w.w)}`
      )
    )
  )
  let px = 0, py = 0
  outer: for (py = 0; py < 100; py++) {
    for (px = 0; px <= COLS.value - def.defaultW; px++) {
      const fits = Array.from({ length: def.defaultW * def.defaultH }, (_, i) =>
        !existingXY.has(`${px + (i % def.defaultW)},${py + Math.floor(i / def.defaultW)}`)
      ).every(Boolean)
      if (fits) break outer
    }
  }
  createAndAddWidget(type, px, py)
}

/**
 * Drop aus Palette: Widget direkt an der Abwurf-Position einfügen.
 */
function insertWidgetAt(type: string, px: number, py: number) {
  createAndAddWidget(type, px, py)
}

// ── Widget entfernen ──────────────────────────────────────────────────────────
function removeSelected() {
  const ids = selectedIds.value
  config.value.widgets = config.value.widgets.filter(w => !ids.has(w.id))
  selectedIds.value = new Set()
}

function removeWidget(id: string) {
  config.value.widgets = config.value.widgets.filter(w => w.id !== id)
  if (selectedIds.value.has(id)) {
    const next = new Set(selectedIds.value)
    next.delete(id)
    selectedIds.value = next
  }
}

// ── Config aktualisieren ──────────────────────────────────────────────────────
function updateConfig(newCfg: Record<string, unknown>) {
  if (!selectedWidget.value) return
  const nextCfg = { ...newCfg }
  if (
    selectedWidget.value.config?.chrome_variant !== undefined
    && !Object.prototype.hasOwnProperty.call(newCfg, 'chrome_variant')
  ) {
    nextCfg.chrome_variant = selectedWidget.value.config.chrome_variant
  }
  selectedWidget.value.config = withWidgetDefaults(selectedWidget.value.type, nextCfg)
}

function setDataPoint(id: string | null) {
  if (!selectedWidget.value) return
  selectedWidget.value.datapoint_id = id
}

function setStatusDataPoint(id: string | null) {
  if (!selectedWidget.value) return
  selectedWidget.value.status_datapoint_id = id
}

// ── Speichern ─────────────────────────────────────────────────────────────────
async function save() {
  saving.value = true
  error.value = ''
  try {
    if (isNew.value) {
      const node = await store.createNode({ name: newPageName.value.trim() || t('editor.newPage'), type: 'PAGE', parent_id: null })
      await store.savePage(node.id, config.value)
      router.push({ name: 'viewer', params: { id: node.id } })
    } else {
      await store.savePage(props.id, config.value)
      router.push({ name: 'viewer', params: { id: props.id } })
    }
  } catch (e: unknown) {
    error.value = e instanceof Error ? e.message : t('common.saveError')
  } finally {
    saving.value = false
  }
}

// ── Grid-Einstellungen ────────────────────────────────────────────────────────
const showSettings = ref(false)
</script>

<template>
  <div
    class="h-screen flex flex-col bg-white dark:bg-gray-950 text-gray-900 dark:text-gray-100 overflow-hidden"
    @mousemove="onMouseMove"
    @mouseup="onMouseUp"
    @mouseleave="onMouseUp"
  >
    <!-- ── Toolbar ──────────────────────────────────────────────────────────── -->
    <header class="border-b border-gray-200 dark:border-gray-800 px-3 sm:px-4 py-2 flex items-center gap-2 sm:gap-3 flex-shrink-0 bg-gray-50 dark:bg-gray-900">
      <Breadcrumb />
      <span class="text-xs font-medium text-blue-500 dark:text-blue-400 bg-blue-500/10 dark:bg-blue-400/10 px-2 py-0.5 rounded">{{ $t('editor.badge') }}</span>
      <button
        class="lg:hidden text-xs text-gray-500 dark:text-gray-300 border border-gray-300 dark:border-gray-700 rounded px-2 py-1"
        @click="showPaletteMobile = true"
      >{{ $t('editor.paletteHeading') }}</button>
      <button
        class="lg:hidden text-xs text-gray-500 dark:text-gray-300 border border-gray-300 dark:border-gray-700 rounded px-2 py-1"
        @click="showConfigMobile = true"
      >⚙️</button>
      <input
        v-if="isNew"
        v-model="newPageName"
        type="text"
        :placeholder="$t('editor.pageNamePlaceholder')"
        class="text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500 w-48"
      />
      <div class="flex-1" />

      <!-- Hell/Dunkel -->
      <button
        class="text-xs text-gray-400 dark:text-gray-500 hover:text-gray-700 dark:hover:text-gray-200 px-2 py-1 rounded transition-colors"
        :title="theme.isDark ? $t('common.darkMode') : $t('common.lightMode')"
        @click="theme.toggle()"
      >{{ theme.isDark ? '☀️' : '🌙' }}</button>
      <AuthButton />

      <!-- Grid-Einstellungen -->
      <button
        class="text-xs text-gray-400 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200 px-2 py-1 rounded transition-colors"
        @click="showSettings = !showSettings"
        :title="$t('editor.gridSettings')"
      >⚙️</button>

      <button
        class="text-sm text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-200 transition-colors px-3 py-1.5 rounded border border-gray-300 dark:border-gray-700"
        @click="router.push(isNew ? { name: 'tree' } : { name: 'viewer', params: { id } })"
      >{{ $t('common.cancel') }}</button>

      <button
        class="text-sm bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white px-4 py-1.5 rounded-lg transition-colors font-medium"
        :disabled="saving"
        @click="save"
      >{{ saving ? $t('editor.saving') : '💾 ' + $t('editor.save') }}</button>
    </header>

    <!-- Grid-Einstellungen Panel -->
    <div v-if="showSettings" class="border-b border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-900 px-4 py-3 flex items-center gap-6 text-sm flex-wrap">
      <label class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
        {{ $t('editor.cols') }}
        <input v-model.number="config.grid_cols" type="number" min="4" max="120"
          class="w-16 bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1 text-gray-900 dark:text-gray-100 text-xs focus:outline-none focus:border-blue-500" />
      </label>
      <label class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
        {{ $t('editor.cellWidth') }}
        <input v-model.number="config.grid_cell_width" type="number" min="10" max="300" step="5"
          class="w-20 bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1 text-gray-900 dark:text-gray-100 text-xs focus:outline-none focus:border-blue-500" />
      </label>
      <label class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
        {{ $t('editor.rowHeight') }}
        <input v-model.number="config.grid_row_height" type="number" min="10" max="300" step="5"
          class="w-20 bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1 text-gray-900 dark:text-gray-100 text-xs focus:outline-none focus:border-blue-500" />
      </label>
      <div class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
        <span>{{ $t('editor.backgroundImage') }}</span>
        <button
          class="text-xs px-2 py-1 rounded border border-gray-300 dark:border-gray-700 hover:bg-gray-100 dark:hover:bg-gray-800"
          :disabled="uploadingBackground"
          @click="openBackgroundFilePicker"
        >{{ uploadingBackground ? $t('editor.uploading') : $t('editor.uploadBackground') }}</button>
        <button
          class="text-xs px-2 py-1 rounded border border-gray-300 dark:border-gray-700 hover:bg-gray-100 dark:hover:bg-gray-800"
          @click="clearBackground"
        >{{ $t('editor.noBackground') }}</button>
        <input
          ref="backgroundFileInput"
          type="file"
          accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp"
          class="hidden"
          @change="onBackgroundFiles"
        />
      </div>
      <div class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
        <span>{{ $t('editor.backgroundFit') }}</span>
        <div class="flex flex-col gap-1 min-w-[220px]">
          <select
            v-model="backgroundFit"
            class="bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1 text-xs text-gray-900 dark:text-gray-100"
            :disabled="!selectedBackgroundName"
            @change="updateBackgroundPresentation"
          >
            <option v-for="mode in backgroundFitOptions" :key="mode" :value="mode">
              {{ $t(`editor.backgroundFitMode.${mode}`) }}
            </option>
          </select>
          <p class="pt-0.5 text-[11px] text-gray-400 dark:text-gray-500">
            ℹ {{ $t(`editor.backgroundFitHint.${backgroundFit}`) }}
          </p>
        </div>
      </div>
      <div class="flex items-center gap-2 text-gray-500 dark:text-gray-400">
        <span>{{ $t('editor.backgroundPosition') }}</span>
        <select
          v-model="backgroundPosition"
          class="bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1 text-xs text-gray-900 dark:text-gray-100"
          :disabled="!selectedBackgroundName"
          @change="updateBackgroundPresentation"
        >
          <option v-for="pos in backgroundPositionOptions" :key="pos" :value="pos">
            {{ $t(`editor.backgroundPosMode.${pos}`) }}
          </option>
        </select>
      </div>
      <span class="text-xs text-gray-400 dark:text-gray-600">
        {{ $t('editor.gridInfo', { w: CELL_W, h: CELL_H, total: canvasGridWidth }) }}
      </span>
      <span v-if="backgroundUploadError" class="text-xs text-red-500 dark:text-red-400">
        {{ backgroundUploadError }}
      </span>
      <span v-if="backgroundsError" class="text-xs text-red-500 dark:text-red-400">
        {{ backgroundsError }}
      </span>
      <div class="w-full border-t border-gray-200 dark:border-gray-800 pt-3 space-y-2">
        <div class="flex items-center gap-2">
          <input
            v-model="backgroundSearch"
            type="text"
            :placeholder="$t('editor.searchBackground')"
            class="w-full max-w-xs bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1 text-xs text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
          />
          <span class="text-xs text-gray-400 dark:text-gray-600">
            {{ backgroundsLoading ? $t('common.loading') : `${backgroundItems.length}` }}
          </span>
        </div>
        <div v-if="filteredBackgrounds.length === 0" class="text-xs text-gray-400 dark:text-gray-600">
          {{ $t('editor.noBackgrounds') }}
        </div>
        <div v-else class="flex flex-wrap gap-2 max-h-40 overflow-y-auto">
          <button
            v-for="bg in filteredBackgrounds"
            :key="bg.name"
            type="button"
            class="group w-24 rounded border text-left overflow-hidden"
            :class="selectedBackgroundName === bg.name ? 'border-blue-500 ring-1 ring-blue-500' : 'border-gray-300 dark:border-gray-700'"
            @click="selectBackground(bg.name)"
          >
            <div
              class="h-12 bg-center bg-cover bg-no-repeat border-b border-gray-200 dark:border-gray-700"
              :style="{ backgroundImage: `url(${bgApi.publicUrl(bg.name)})` }"
            />
            <div
              class="px-1.5 py-1 flex items-center justify-between gap-1 transition-colors"
              :style="backgroundTileLabelStyle(bg.name)"
            >
              <span
                class="text-[10px] truncate"
                :class="selectedBackgroundName === bg.name ? '' : 'text-gray-700 dark:text-gray-300'"
              >{{ bg.name }}</span>
              <span
                class="text-[10px] opacity-0 group-hover:opacity-100 transition-opacity"
                :class="selectedBackgroundName === bg.name ? 'text-current/90' : 'text-red-500 dark:text-red-400'"
                @click.stop="onDeleteBackground(bg.name)"
              >✕</span>
            </div>
          </button>
        </div>
      </div>
    </div>

    <div v-if="loading" class="flex-1 flex items-center justify-center text-gray-400 dark:text-gray-500">{{ $t('common.loading') }}</div>
    <div v-else-if="error" class="flex-1 flex items-center justify-center text-red-500 dark:text-red-400">{{ error }}</div>

    <template v-else>
      <div
        v-if="showPaletteMobile || showConfigMobile"
        class="lg:hidden fixed inset-0 bg-black/40 z-30"
        @click="showPaletteMobile = false; showConfigMobile = false"
      />

      <div class="flex-1 flex min-h-0 relative">

      <!-- ── Widget-Palette (links) ───────────────────────────────────────── -->
      <aside
        class="w-48 flex-shrink-0 bg-gray-50 dark:bg-gray-900 border-r border-gray-200 dark:border-gray-700 overflow-y-auto
               fixed lg:static inset-y-0 left-0 z-40 lg:z-auto transform transition-transform duration-200
               lg:translate-x-0"
        :class="showPaletteMobile ? 'translate-x-0 w-72' : '-translate-x-full lg:w-48'"
      >
        <div class="lg:hidden flex items-center justify-between px-3 py-2 border-b border-gray-200 dark:border-gray-700">
          <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">{{ $t('editor.paletteHeading') }}</span>
          <button class="text-xs text-gray-500 dark:text-gray-300" @click="showPaletteMobile = false">✕</button>
        </div>
        <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider px-3 pt-3 pb-2">{{ $t('editor.title') }}</p>
        <div class="space-y-0.5 px-2 pb-3">
          <button
            v-for="w in sortedWidgets"
            :key="w.type"
            class="w-full flex items-center gap-2.5 px-2 py-2 rounded-lg text-sm text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 hover:text-gray-900 dark:hover:text-white transition-colors text-left cursor-grab active:cursor-grabbing"
            draggable="true"
            @click="insertWidget(w.type)"
            @dragstart="onPaletteDragStart($event, w.type)"
            @dragend="onPaletteDragEnd"
          >
            <span class="text-lg leading-none w-6 text-center">{{ w.icon }}</span>
            <span class="text-sm">{{ widgetLabel(w.label) }}</span>
          </button>
        </div>
        <div class="px-3 pt-2 pb-3 border-t border-gray-200 dark:border-gray-700">
          <p class="text-xs text-gray-400 dark:text-gray-600">{{ $t('editor.hintClick') }}</p>
          <p class="text-xs text-gray-400 dark:text-gray-600">{{ $t('editor.hintPaletteDrag') }}</p>
          <p class="text-xs text-gray-400 dark:text-gray-600">{{ $t('editor.hintDrag') }}</p>
          <p class="text-xs text-gray-400 dark:text-gray-600">{{ $t('editor.hintResize') }}</p>
          <p class="text-xs text-gray-400 dark:text-gray-600">{{ $t('editor.hintDelete') }}</p>
          <p class="text-xs text-gray-400 dark:text-gray-600">{{ $t('editor.hintMultiSelect') }}</p>
        </div>
      </aside>

      <!-- ── Grid-Canvas (Mitte) ─────────────────────────────────────────── -->
      <div class="flex-1 overflow-auto bg-white dark:bg-gray-950">
        <div
          ref="canvasRef"
          class="relative"
          :style="{
            width: canvasGridWidth + 'px',
            minWidth: '100%',
            height: canvasHeight + 'px',
            ...canvasStyle,
            cursor: drag ? (drag.type === 'move' ? 'grabbing' : 'se-resize') : (marquee ? 'crosshair' : 'default'),
            userSelect: (drag || marquee) ? 'none' : 'auto',
          }"
          @mousedown="onCanvasMouseDown"
          @dragover="onCanvasDragOver"
          @dragleave="onCanvasDragLeave"
          @drop="onCanvasDrop"
        >
          <!-- Drop-Vorschau beim Ziehen aus der Palette -->
          <div
            v-if="paletteDropPreview && paletteDragType"
            class="absolute pointer-events-none rounded-xl border-2 border-dashed border-blue-400 bg-blue-400/10 z-50 transition-none"
            :style="(() => {
              const def = WidgetRegistry.get(paletteDragType)
              const dw  = def?.defaultW ?? 2
              const dh  = def?.defaultH ?? 2
              const cx  = Math.max(0, Math.min(paletteDropPreview.x, COLS - dw))
              const cy  = Math.max(0, paletteDropPreview.y)
              return {
                left:   `${cx * CELL_W}px`,
                top:    `${cy * CELL_H}px`,
                width:  `${dw * CELL_W}px`,
                height: `${dh * CELL_H}px`,
              }
            })()"
          />
          <!-- Rahmen-Auswahl (Marquee) -->
          <div
            v-if="marqueeRect"
            class="absolute pointer-events-none border-2 border-blue-400 bg-blue-400/10 z-40"
            :style="{
              left:   marqueeRect.left + 'px',
              top:    marqueeRect.top + 'px',
              width:  marqueeRect.width + 'px',
              height: marqueeRect.height + 'px',
            }"
          />
          <!-- Widgets -->
          <div
            v-for="w in config.widgets"
            :key="w.id"
            class="absolute transition-[border-color,box-shadow] group"
            :class="[
              widgetChrome(w),
              selectedIds.has(w.id)
                ? '!border-2 !border-blue-500 shadow-lg shadow-blue-500/30 z-10'
                : 'hover:border-gray-400 dark:hover:border-gray-500 z-0',
              drag?.type === 'move' && drag.widgetIds.includes(w.id) ? 'opacity-90' : '',
            ]"
            :style="widgetStyle(w)"
            :data-widget-id="w.id"
            @mousedown="startDrag($event, w)"
          >
            <!-- Widget-Vorschau (echte Komponente, editorMode=true) -->
            <div class="w-full h-full pointer-events-none">
              <component
                :is="WidgetRegistry.get(w.type)?.component"
                v-if="WidgetRegistry.get(w.type)"
                :config="w.config"
                :datapoint-id="w.datapoint_id"
                :value="null"
                :status-value="null"
                :editor-mode="true"
                :page-id="isNew ? null : props.id"
                :session-token="editorPageSessionToken"
                :h="w.h"
                v-bind="widgetPathProps(w.type, w.id)"
              />
              <MissingWidget v-else :widget-type="w.type" />
            </div>

            <!-- Fehler-Badge: fehlende Datenpunkt-Referenz -->
            <div
              v-if="widgetHasError(w)"
              class="absolute top-1 right-7 z-20 flex items-center justify-center w-5 h-5 rounded-full bg-red-500 text-white font-bold text-xs leading-none pointer-events-none shadow"
              :title="$t('editor.brokenDpRef')"
            >!</div>

            <!-- Widget-Label (nur sichtbar wenn selektiert oder hover) -->
            <div
              class="absolute top-0 left-0 right-0 flex items-center justify-between px-2 py-1 bg-white/80 dark:bg-gray-900/80 backdrop-blur-sm opacity-0 group-hover:opacity-100 transition-opacity"
              :class="{ '!opacity-100': selectedIds.has(w.id) }"
            >
              <span class="text-xs text-gray-700 dark:text-gray-300 font-medium">
                {{ w.name || (WidgetRegistry.get(w.type)?.label ? widgetLabel(WidgetRegistry.get(w.type)!.label) : w.type) }}
              </span>
              <button
                class="text-xs text-gray-400 dark:text-gray-500 hover:text-red-500 dark:hover:text-red-400 transition-colors ml-2"
                @click.stop="removeWidget(w.id)"
              >✕</button>
            </div>

            <!-- Resize-Handle (unten-rechts) -->
            <div
              class="absolute bottom-0 right-0 w-5 h-5 flex items-end justify-end pb-1 pr-1 cursor-se-resize opacity-0 group-hover:opacity-100 transition-opacity"
              :class="{ '!opacity-100': selectedIds.has(w.id) }"
              @mousedown.stop="startResize($event, w)"
            >
              <svg width="10" height="10" viewBox="0 0 10 10" class="text-gray-400">
                <path d="M2 9 L9 2 M5 9 L9 5 M8 9 L9 8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>
              </svg>
            </div>
          </div>

          <!-- Leerer Zustand -->
          <div
            v-if="config.widgets.length === 0"
            class="absolute inset-0 flex flex-col items-center justify-center gap-3 text-gray-400 dark:text-gray-600 pointer-events-none"
          >
            <span class="text-5xl">📐</span>
            <span class="text-sm">{{ $t('editor.hintEmpty') }}</span>
          </div>
        </div>
      </div>

      <!-- ── Config-Panel (rechts) ───────────────────────────────────────── -->
      <aside
        class="w-72 flex-shrink-0 bg-gray-50 dark:bg-gray-900 border-l border-gray-200 dark:border-gray-700 overflow-y-auto flex flex-col
               fixed lg:relative inset-y-0 right-0 z-40 lg:z-auto transform transition-transform duration-200
               lg:translate-x-0"
        :class="showConfigMobile ? 'translate-x-0 w-80 max-w-[90vw]' : 'translate-x-full lg:w-[var(--config-panel-w)]'"
        :style="{ '--config-panel-w': configPanelWidth + 'px' }"
      >
        <div
          class="hidden lg:block absolute top-0 left-0 h-full w-1.5 -translate-x-1/2 cursor-ew-resize z-10 hover:bg-blue-500/40"
          :class="{ 'bg-blue-500/40': isResizingConfigPanel }"
          @pointerdown="startConfigPanelResize"
          :title="$t('editor.resizeConfigPanel')"
        />
        <div class="lg:hidden flex items-center justify-between px-3 py-2 border-b border-gray-200 dark:border-gray-700">
          <span class="text-sm font-semibold text-gray-700 dark:text-gray-200">{{ $t('editor.configuration') }}</span>
          <button class="text-xs text-gray-500 dark:text-gray-300" @click="showConfigMobile = false">✕</button>
        </div>
        <template v-if="selectedWidget && selectedDef">
          <!-- Header -->
          <div class="flex items-center justify-between px-4 py-3 border-b border-gray-200 dark:border-gray-700 bg-gray-100/50 dark:bg-gray-800/50">
            <div class="flex items-center gap-2">
              <span class="text-lg">{{ selectedDef.icon }}</span>
              <span class="text-sm font-semibold text-gray-900 dark:text-gray-100">{{ widgetLabel(selectedDef.label) }}</span>
            </div>
            <button
              class="text-xs text-red-500 dark:text-red-400 hover:text-red-600 dark:hover:text-red-300 transition-colors flex items-center gap-1 px-2 py-1 rounded hover:bg-red-500/10"
              @click="removeSelected"
            >
              🗑 {{ $t('editor.removeWidget') }}
            </button>
          </div>

          <div class="p-4 space-y-5 flex-1">
            <!-- Widget-Name -->
            <div>
              <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider mb-2">{{ $t('editor.widgetName') }}</p>
              <input
                v-model="selectedWidget.name"
                type="text"
                :placeholder="$t('editor.widgetNamePlaceholder')"
                class="w-full bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
              />
            </div>

            <!-- Position & Größe -->
            <div>
              <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider mb-2">{{ $t('editor.positionSize') }}</p>
              <div class="grid grid-cols-4 gap-1.5 text-xs">
                <div>
                  <label class="block text-gray-400 dark:text-gray-500 mb-0.5">{{ $t('editor.posX') }}</label>
                  <input v-model.number="selectedWidget.x" type="number" min="0"
                    :max="COLS - selectedWidget.w"
                    class="w-full bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-1.5 py-1 text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500" />
                </div>
                <div>
                  <label class="block text-gray-400 dark:text-gray-500 mb-0.5">{{ $t('editor.posY') }}</label>
                  <input v-model.number="selectedWidget.y" type="number" min="0"
                    class="w-full bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-1.5 py-1 text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500" />
                </div>
                <div>
                  <label class="block text-gray-400 dark:text-gray-500 mb-0.5">{{ $t('editor.widthShort') }}</label>
                  <input v-model.number="selectedWidget.w" type="number" :min="selectedDef.minW" :max="COLS"
                    class="w-full bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-1.5 py-1 text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500" />
                </div>
                <div>
                  <label class="block text-gray-400 dark:text-gray-500 mb-0.5">{{ $t('editor.heightShort') }}</label>
                  <input v-model.number="selectedWidget.h" type="number" :min="selectedDef.minH"
                    class="w-full bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-1.5 py-1 text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500" />
                </div>
              </div>
            </div>

            <!-- Objekt (Schreib-/Lese-Objekt) -->
            <div v-if="!selectedDef.noDatapoint">
              <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider mb-2">
                {{ selectedDef.supportsStatusDatapoint ? $t('editor.writeDatapoint') : $t('editor.datapoint') }}
              </p>
              <DataPointPicker
                :model-value="selectedWidget.datapoint_id"
                :compatible-types="selectedDef.compatibleTypes"
                @update:model-value="setDataPoint"
              />
              <p class="text-xs text-gray-400 dark:text-gray-600 mt-1">
                {{ $t('editor.compatible', { types: selectedDef.compatibleTypes.join(', ') }) }}
              </p>
            </div>

            <!-- Status-Objekt (nur für schreibende Widgets) -->
            <div v-if="selectedDef.supportsStatusDatapoint">
              <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider mb-1">
                {{ $t('editor.statusDatapoint') }}
              </p>
              <p class="text-xs text-gray-400 dark:text-gray-600 mb-2">
                {{ $t('editor.statusDatapointHint') }}
              </p>
              <DataPointPicker
                :model-value="selectedWidget.status_datapoint_id"
                :compatible-types="selectedDef.compatibleTypes"
                @update:model-value="setStatusDataPoint"
              />
            </div>

            <!-- Darstellung (Chrome-Variante) -->
            <div>
              <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider mb-2">{{ $t('editor.appearance') }}</p>
              <select
                :value="(selectedWidget.config?.chrome_variant as string) ?? 'default'"
                class="w-full bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-700 rounded px-2 py-1.5 text-sm text-gray-900 dark:text-gray-100 focus:outline-none focus:border-blue-500"
                @change="updateConfig({ ...selectedWidget.config, chrome_variant: ($event.target as HTMLSelectElement).value === 'default' ? undefined : ($event.target as HTMLSelectElement).value })"
              >
                <option value="default">{{ $t('editor.chromeVariant.default') }}</option>
                <option value="flat">{{ $t('editor.chromeVariant.flat') }}</option>
                <option value="outline">{{ $t('editor.chromeVariant.outline') }}</option>
              </select>
            </div>

            <!-- Widget-Config -->
            <div>
              <p class="text-xs font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-wider mb-2">{{ $t('editor.configuration') }}</p>
              <component
                :is="selectedDef.configComponent"
                :key="selectedWidget.id"
                :model-value="selectedWidget.config"
                :widget-id="selectedWidget.id"
                @update:model-value="updateConfig"
              />
            </div>
          </div>
        </template>

        <!-- Mehrere Widgets gewählt (issue #1036) -->
        <div v-else-if="selectedIds.size > 1" class="flex-1 flex flex-col">
          <div class="flex items-center justify-between px-4 py-3 border-b border-gray-200 dark:border-gray-700 bg-gray-100/50 dark:bg-gray-800/50">
            <span class="text-sm font-semibold text-gray-900 dark:text-gray-100">
              {{ $t('editor.multiSelect.count', { n: selectedIds.size }) }}
            </span>
            <button
              class="text-xs text-red-500 dark:text-red-400 hover:text-red-600 dark:hover:text-red-300 transition-colors flex items-center gap-1 px-2 py-1 rounded hover:bg-red-500/10"
              @click="removeSelected"
            >
              🗑 {{ $t('editor.multiSelect.removeAll') }}
            </button>
          </div>
          <div class="flex-1 flex items-center justify-center px-6">
            <p class="text-sm text-gray-400 dark:text-gray-500 text-center">{{ $t('editor.multiSelect.hint') }}</p>
          </div>
        </div>

        <!-- Kein Widget gewählt -->
        <div v-else class="flex-1 flex flex-col items-center justify-center gap-3 text-center px-6">
          <span class="text-4xl text-gray-300 dark:text-gray-700">👆</span>
          <p class="text-sm text-gray-400 dark:text-gray-500">{{ $t('editor.hintNoSelection') }}</p>
          <p class="text-xs text-gray-400 dark:text-gray-600 mt-2">
            {{ config.widgets.length }} {{ config.widgets.length === 1 ? $t('editor.widgetCountSingular') : $t('editor.widgetCountPlural') }}
          </p>
        </div>
      </aside>

      </div>
    </template>
  </div>
</template>
