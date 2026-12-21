<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useDatapointsStore } from '@/stores/datapoints'
import { useFormatStore } from '@/stores/format'
import { useIcons } from '@/composables/useIcons'

type FlowDirection = 'to_house' | 'from_house' | 'bidirectional'

interface EntityConfig {
  id: string
  label: string
  icon: string
  color: string
  direction: FlowDirection
  unit: string
  decimals: number
  invert: boolean
  secondary_dp_id: string
  secondary_label: string
  secondary_unit: string
  secondary_decimals: number
}

interface Point { x: number; y: number }

const props = defineProps<{
  config: Record<string, unknown>
  datapointId: string | null
  value: null
  editorMode: boolean
  w?: number
  h?: number
}>()

const dpStore = useDatapointsStore()
// Anzeige folgt dem konfigurierten Regionalformat (Issue #1073).
const format = useFormatStore()
const { t } = useI18n()

// ── Config ────────────────────────────────────────────────────────────────────

const widgetLabel  = computed(() => (props.config.label      as string | undefined) ?? '')
const houseIcon    = computed(() => (props.config.house_icon  as string | undefined) ?? '🏠')
const houseDpId    = computed(() => (props.config.house_dp    as string | undefined) ?? '')
const houseUnit    = computed(() => (props.config.house_unit  as string | undefined) ?? 'W')
const houseDec     = computed(() => (props.config.house_decimals as number | undefined) ?? 1)

const entities = computed<EntityConfig[]>(() => {
  const raw = (props.config.entities as Partial<EntityConfig>[] | undefined) ?? []
  return raw.filter((e) => !!e.id).map((e) => ({
    id: e.id!,
    label: e.label ?? '',
    icon: e.icon ?? '⚡',
    color: e.color ?? '#60a5fa',
    direction: e.direction ?? 'bidirectional',
    unit: e.unit ?? 'W',
    decimals: e.decimals ?? 1,
    invert: e.invert ?? false,
    secondary_dp_id: e.secondary_dp_id ?? '',
    secondary_label: e.secondary_label ?? '',
    secondary_unit: e.secondary_unit ?? '',
    secondary_decimals: e.secondary_decimals ?? 0,
  }))
})

// ── SVG icon data URLs (for rendering SVG icons inside the <svg> canvas) ──────

const { getSvg, isSvgIcon, svgIconName } = useIcons()
const svgDataUrls = ref<Record<string, string>>({})

async function loadSvgDataUrl(iconValue: string) {
  if (!isSvgIcon(iconValue)) return
  const name = svgIconName(iconValue)
  if (svgDataUrls.value[name]) return
  const svg = await getSvg(name)
  if (svg) {
    svgDataUrls.value[name] = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
  }
}

watch(
  entities,
  async (ents) => { for (const e of ents) await loadSvgDataUrl(e.icon) },
  { immediate: true },
)

watch(houseIcon, loadSvgDataUrl, { immediate: true })

// ── Values ────────────────────────────────────────────────────────────────────

function formatPower(watts: number, unit: string, decimals: number): string {
  const u = unit || 'W'
  if ((u === 'W' || u === 'Watt') && Math.abs(watts) >= 1000) {
    return format.fmtNumber(watts / 1000, { decimals: Math.max(1, decimals) }) + '\u202FkW'
  }
  return format.fmtNumber(watts, { decimals }) + '\u202F' + u
}

/** isSource: true = Energie fliesst zum Haus (Punkt von Knoten → Mitte) */
function resolveIsSource(power: number, direction: FlowDirection): boolean {
  if (direction === 'to_house')   return true
  if (direction === 'from_house') return false
  // bidirectional: positiver Wert → Quelle (Richtung Haus)
  return power >= 0
}

/**
 * Zweite Wertzeile eines Knotens (#1565), z.B. der SoC einer Batterie. Sie
 * zeigt den Wert nur an; Flussrichtung und Animation bleiben beim Primärobjekt.
 * null = kein Zweitobjekt konfiguriert, die Zeile entfällt.
 */
function secondaryValue(e: EntityConfig): string | null {
  if (!e.secondary_dp_id) return null
  let value: string
  if (props.editorMode) {
    value = '—'
  } else {
    const dp = dpStore.getValue(e.secondary_dp_id)
    if (dp === null) {
      value = '…'
    } else {
      const raw = typeof dp.v === 'number' ? dp.v : parseFloat(String(dp.v))
      if (isNaN(raw)) {
        value = '—'
      } else {
        // Wie die erste Wertzeile: die Einheit des Objekts hat Vorrang, die
        // eingetragene gilt für ein Objekt ohne oder mit leerer Einheit.
        const unit = dp.u || e.secondary_unit
        value = format.fmtNumber(raw, { decimals: e.secondary_decimals }) + (unit ? '\u202F' + unit : '')
      }
    }
  }
  return e.secondary_label
    ? t('widgets.energiefluss.secondaryLine', { label: e.secondary_label, value })
    : value
}

interface EntityDisplay {
  label: string
  icon: string
  color: string
  power: number
  displayValue: string
  active: boolean
  isSource: boolean
  secondaryValue: string | null
}

const displays = computed<EntityDisplay[]>(() =>
  entities.value.map((e): EntityDisplay => {
    if (props.editorMode) {
      return {
        label: e.label || e.id,
        icon: e.icon,
        color: e.color,
        power: 0,
        displayValue: '—',
        active: false,
        isSource: resolveIsSource(0, e.direction),
        secondaryValue: secondaryValue(e),
      }
    }
    const dp = dpStore.getValue(e.id)
    if (dp === null) {
      return {
        label: e.label || e.id,
        icon: e.icon,
        color: e.color,
        power: 0,
        displayValue: '…',
        active: false,
        isSource: resolveIsSource(0, e.direction),
        secondaryValue: secondaryValue(e),
      }
    }
    const raw = typeof dp.v === 'number' ? dp.v : parseFloat(String(dp.v))
    const power = isNaN(raw) ? 0 : (e.invert ? -raw : raw)
    // Ein Objekt ohne Einheit liefert je nach Quelle null oder "" (#1565).
    const unit = dp.u || e.unit
    return {
      label: e.label || e.id,
      icon: e.icon,
      color: e.color,
      power,
      displayValue: formatPower(power, unit, e.decimals),
      active: Math.abs(power) > 1,
      isSource: resolveIsSource(power, e.direction),
      secondaryValue: secondaryValue(e),
    }
  })
)

// ── SVG Layout ────────────────────────────────────────────────────────────────

const VB = 280
const CX = 140
const CY = 140
const ENTITY_RADIUS = 88
const ENTITY_R = 16

function entityPos(i: number, total: number): Point {
  const angle = (i / total) * 2 * Math.PI - Math.PI / 2
  return {
    x: CX + ENTITY_RADIUS * Math.cos(angle),
    y: CY + ENTITY_RADIUS * Math.sin(angle),
  }
}

const positions = computed<Point[]>(() =>
  displays.value.map((_, i) => entityPos(i, displays.value.length))
)

type TextSide = 'above' | 'below' | 'left' | 'right'

function textSide(pos: Point): TextSide {
  const dx = pos.x - CX
  const dy = pos.y - CY
  if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? 'right' : 'left'
  return dy > 0 ? 'below' : 'above'
}

interface TextLayout {
  labelX: number
  labelY: number
  valueX: number
  valueY: number
  secondaryY: number
  anchor: string
}

const TEXT_GAP = 7
const LINE_H = 9

/**
 * Beschriftung, Wert und optionale zweite Wertzeile stehen untereinander am
 * Knoten. Über einem Knoten bleibt der Leistungswert direkt am Kreis, die
 * zweite Zeile steht zwischen Beschriftung und Wert und schiebt die
 * Beschriftung nach oben. Unter einem Knoten kommt sie zuunterst dazu.
 * Links/rechts bleibt der Block vertikal zentriert, mit der zweiten Zeile
 * zuunterst.
 */
function getTextLayout(pos: Point, hasSecondary: boolean): TextLayout {
  const side = textSide(pos)
  switch (side) {
    case 'above': {
      const bottom = pos.y - ENTITY_R - TEXT_GAP
      return { labelX: pos.x, labelY: bottom - LINE_H - (hasSecondary ? LINE_H : 0),
               valueX: pos.x, valueY: bottom, secondaryY: bottom - LINE_H, anchor: 'middle' }
    }
    case 'below': {
      const top = pos.y + ENTITY_R + TEXT_GAP + 1
      return { labelX: pos.x, labelY: top,
               valueX: pos.x, valueY: top + LINE_H, secondaryY: top + 2 * LINE_H, anchor: 'middle' }
    }
    case 'right':
    case 'left': {
      const x = side === 'right' ? pos.x + ENTITY_R + TEXT_GAP : pos.x - ENTITY_R - TEXT_GAP
      const labelY = pos.y - 4 - (hasSecondary ? LINE_H / 2 : 0)
      return { labelX: x, labelY,
               valueX: x, valueY: labelY + 10, secondaryY: labelY + 10 + LINE_H,
               anchor: side === 'right' ? 'start' : 'end' }
    }
  }
}

const textLayouts = computed<TextLayout[]>(() =>
  positions.value.map((pos, i) => getTextLayout(pos, displays.value[i].secondaryValue !== null))
)

// ── Hausverbrauch ─────────────────────────────────────────────────────────────

const houseDisplay = computed<string>(() => {
  if (props.editorMode) return '—'
  if (!houseDpId.value) return ''
  const dp = dpStore.getValue(houseDpId.value)
  if (dp === null) return '…'
  const raw = typeof dp.v === 'number' ? dp.v : parseFloat(String(dp.v))
  if (isNaN(raw)) return '—'
  return formatPower(raw, dp.u || houseUnit.value, houseDec.value)
})

// ── Sichtbereich an den Inhalt anpassen ──────────────────────────────────────

/**
 * Beschriftungen seitlicher Knoten können über den 280er-Rahmen hinausragen,
 * z.B. «SoC 78 %» rechts (#1565) oder eine lange Bezeichnung. Nach dem Rendern
 * wird der Rahmen deshalb um den Überstand erweitert, symmetrisch, damit das
 * Haus in der Mitte bleibt. Passt alles hinein, bleibt er bei 0 0 280 280.
 *
 * Die SVG rendert Text mit text-rendering="geometricPrecision". Sonst misst
 * Chromium Text abhängig vom Darstellungsmassstab (Hinting bei kleinen
 * Pixelgrössen): Jeder neue Rahmen änderte den Massstab und damit die nächste
 * Messung, und der Rahmen pendelte bei unverändertem Wert hin und her.
 */
const svgEl = ref<SVGSVGElement | null>(null)
const viewBox = ref(`0 0 ${VB} ${VB}`)
const FIT_PAD = 2

function fitViewBox() {
  const svg = svgEl.value
  if (!svg || typeof svg.getBBox !== 'function') return
  let bb: DOMRect
  try {
    bb = svg.getBBox()
  } catch {
    return // nicht gerendert (Firefox wirft dann)
  }
  // Ein verborgenes Widget misst 0×0; dann den letzten Rahmen behalten.
  if (bb.width === 0 && bb.height === 0) return
  const mx = Math.max(0, FIT_PAD - bb.x, bb.x + bb.width + FIT_PAD - VB)
  const my = Math.max(0, FIT_PAD - bb.y, bb.y + bb.height + FIT_PAD - VB)
  viewBox.value = `${-mx} ${-my} ${VB + 2 * mx} ${VB + 2 * my}`
}

/*
 * Die Breite eines Textes ändert sich auch ohne neuen Wert, etwa wenn Inter
 * (display=swap) erst nach dem Mount geladen ist. Ein ResizeObserver auf dem
 * Inhalt misst dann neu; das Laden einer Schrift löst die Messung zusätzlich
 * aus, falls ein Browser SVG-Inhalte nicht beobachten kann.
 */
const contentEl = ref<SVGGElement | null>(null)
let contentObserver: ResizeObserver | null = null
const fontSet = document.fonts as FontFaceSet | undefined

watch(contentEl, (el) => {
  contentObserver?.disconnect()
  contentObserver = null
  if (!el || typeof ResizeObserver === 'undefined') return
  contentObserver = new ResizeObserver(() => fitViewBox())
  contentObserver.observe(el)
}, { flush: 'post' })

onMounted(() => {
  fitViewBox()
  fontSet?.addEventListener('loadingdone', fitViewBox)
  void fontSet?.ready.then(fitViewBox)
})
onBeforeUnmount(() => {
  contentObserver?.disconnect()
  fontSet?.removeEventListener('loadingdone', fitViewBox)
})
watch([displays, houseDisplay], fitViewBox, { flush: 'post' })

// Animation speed: faster at higher power
function animDur(power: number): string {
  const s = Math.max(0.6, Math.min(5, 4000 / Math.max(50, Math.abs(power))))
  return `${s.toFixed(2)}s`
}
</script>

<template>
  <div class="flex flex-col w-full h-full select-none overflow-hidden">
    <p
      v-if="widgetLabel"
      class="text-xs text-center text-gray-500 dark:text-gray-400 pt-1 px-2 truncate shrink-0"
    >
      {{ widgetLabel }}
    </p>

    <div
      v-if="displays.length === 0"
      class="flex-1 flex items-center justify-center text-gray-400 dark:text-gray-500 text-xs text-center p-4"
    >
      {{ $t('widgets.energiefluss.emptyLine1') }}<br />{{ $t('widgets.energiefluss.emptyLine2') }}
    </div>

    <svg
      v-else
      ref="svgEl"
      :viewBox="viewBox"
      text-rendering="geometricPrecision"
      class="flex-1 w-full min-h-0"
      xmlns="http://www.w3.org/2000/svg"
    >
      <!-- Paths for animateMotion: from entity → center -->
      <defs>
        <path
          v-for="(pos, i) in positions"
          :key="`ef-path-${i}`"
          :id="`ef-path-${i}`"
          :d="`M ${pos.x} ${pos.y} L ${CX} ${CY}`"
        />
      </defs>

      <g ref="contentEl">

      <!-- Connecting lines (use node color) -->
      <line
        v-for="(pos, i) in positions"
        :key="`ef-line-${i}`"
        :x1="CX" :y1="CY"
        :x2="pos.x" :y2="pos.y"
        stroke-width="1.5"
        :stroke="displays[i].color"
        :stroke-opacity="displays[i].active ? 0.55 : 0.2"
      />

      <!-- Animated flow dots (node color, direction config-driven) -->
      <circle
        v-for="(d, i) in displays"
        v-show="d.active"
        :key="`ef-dot-${i}`"
        :data-testid="`ef-dot-${i}`"
        r="3.5"
        :fill="d.color"
      >
        <animateMotion
          :dur="animDur(d.power)"
          repeatCount="indefinite"
          :keyPoints="d.isSource ? '0;1' : '1;0'"
          keyTimes="0;1"
          calcMode="linear"
        >
          <mpath :href="`#ef-path-${i}`" />
        </animateMotion>
      </circle>

      <!-- Center: house -->
      <circle
        :cx="CX" :cy="CY" r="22"
        fill="transparent"
        stroke="#6b7280"
        stroke-width="1.5"
        stroke-opacity="0.6"
      />
      <!-- Icon: immer zentriert im Kreis -->
      <text
        v-if="!isSvgIcon(houseIcon)"
        :x="CX" :y="CY"
        text-anchor="middle"
        dominant-baseline="central"
        font-size="20"
        style="user-select: none;"
      >{{ houseIcon }}</text>
      <image
        v-else-if="svgDataUrls[svgIconName(houseIcon)]"
        :href="svgDataUrls[svgIconName(houseIcon)]"
        :x="CX - 10" :y="CY - 10"
        width="20" height="20"
        class="brightness-0 dark:invert"
      />
      <!-- Hausverbrauch unterhalb des Kreises -->
      <text
        v-if="houseDisplay"
        :x="CX" :y="CY + 28"
        text-anchor="middle"
        dominant-baseline="central"
        font-size="7"
        fill="#d1d5db"
        data-testid="ef-house-value"
      >{{ houseDisplay }}</text>

      <!-- Entity nodes -->
      <g v-for="(d, i) in displays" :key="`ef-entity-${i}`">
        <!-- Entity circle (node color) -->
        <circle
          :cx="positions[i].x"
          :cy="positions[i].y"
          :r="ENTITY_R"
          fill="transparent"
          stroke-width="1.5"
          :stroke="d.color"
          :stroke-opacity="d.active ? 0.85 : 0.35"
        />
        <!-- Entity icon: emoji -->
        <text
          v-if="!isSvgIcon(d.icon)"
          :x="positions[i].x"
          :y="positions[i].y"
          text-anchor="middle"
          dominant-baseline="central"
          font-size="17"
          style="user-select: none;"
        >{{ d.icon }}</text>
        <!-- Entity icon: imported SVG — black in light mode, white in dark mode -->
        <image
          v-else-if="svgDataUrls[svgIconName(d.icon)]"
          :href="svgDataUrls[svgIconName(d.icon)]"
          :x="positions[i].x - 8"
          :y="positions[i].y - 8"
          width="16"
          height="16"
          class="brightness-0 dark:invert"
          :data-testid="`ef-svgicon-${i}`"
        />

        <!-- Entity label -->
        <text
          :x="textLayouts[i].labelX"
          :y="textLayouts[i].labelY"
          :text-anchor="textLayouts[i].anchor"
          dominant-baseline="auto"
          font-size="8"
          fill="#9ca3af"
        >{{ d.label }}</text>

        <!-- Power value (node color when active) -->
        <text
          :x="textLayouts[i].valueX"
          :y="textLayouts[i].valueY"
          :text-anchor="textLayouts[i].anchor"
          dominant-baseline="auto"
          font-size="8"
          :fill="d.active ? d.color : '#6b7280'"
          :data-testid="`ef-value-${i}`"
        >{{ d.displayValue }}</text>

        <!-- Zweite Wertzeile (#1565), nur mit konfiguriertem Zweitobjekt -->
        <text
          v-if="d.secondaryValue !== null"
          :x="textLayouts[i].valueX"
          :y="textLayouts[i].secondaryY"
          :text-anchor="textLayouts[i].anchor"
          dominant-baseline="auto"
          font-size="7.5"
          fill="#9ca3af"
          :data-testid="`ef-secondary-${i}`"
        >{{ d.secondaryValue }}</text>
      </g>
      </g>
    </svg>
  </div>
</template>
