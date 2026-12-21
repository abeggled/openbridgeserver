<template>
  <div class="viz-root" data-testid="knx-bus-trend">
    <div class="flex flex-wrap items-center gap-4 text-xs text-slate-600 dark:text-slate-300">
      <span class="inline-flex items-center gap-1.5"><span class="legend-swatch" style="background: var(--series-1)" />{{ t('knxHealth.trend.logical') }}</span>
      <span class="inline-flex items-center gap-1.5"><span class="legend-swatch" style="background: var(--series-2)" />{{ t('knxHealth.trend.repeated') }}</span>
      <span class="ml-auto text-slate-500 dark:text-slate-400">{{ t('knxHealth.trend.unit') }}</span>
    </div>
    <div v-if="!bars.length" class="py-8 text-center text-sm text-slate-500 dark:text-slate-400" data-testid="knx-bus-trend-empty">{{ t('knxHealth.trend.empty') }}</div>
    <div v-else class="relative mt-2" @mouseleave="hovered = null">
      <svg :viewBox="`0 0 ${WIDTH} ${HEIGHT}`" class="h-40 w-full" preserveAspectRatio="none" role="img" :aria-label="t('knxHealth.trend.aria')">
        <line :x1="0" :x2="WIDTH" :y1="PLOT_BOTTOM" :y2="PLOT_BOTTOM" class="axis" />
        <line :x1="0" :x2="WIDTH" :y1="PLOT_TOP" :y2="PLOT_TOP" class="grid" />
        <g v-for="bar in bars" :key="bar.key">
          <rect
            v-if="bar.logicalHeight > 0"
            :x="bar.x"
            :y="PLOT_BOTTOM - bar.logicalHeight"
            :width="bar.width"
            :height="bar.logicalHeight"
            rx="1"
            style="fill: var(--series-1)"
          />
          <rect
            v-if="bar.repeatedHeight > 0"
            :x="bar.x"
            :y="PLOT_BOTTOM - bar.logicalHeight - bar.repeatedHeight - (bar.logicalHeight > 0 ? GAP : 0)"
            :width="bar.width"
            :height="bar.repeatedHeight"
            rx="1"
            style="fill: var(--series-2)"
          />
          <rect
            :x="bar.slotX"
            :y="0"
            :width="bar.slotWidth"
            :height="HEIGHT"
            fill="transparent"
            :data-testid="`knx-bus-trend-bar-${bar.index}`"
            @mouseenter="hovered = bar"
          />
        </g>
      </svg>
      <div class="pointer-events-none absolute left-0 top-0 text-[10px] text-slate-500 dark:text-slate-400">{{ maxValue }}</div>
      <div
        v-if="hovered"
        class="pointer-events-none absolute top-2 z-10 rounded border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700 shadow dark:border-slate-600 dark:bg-slate-800 dark:text-slate-200"
        :style="{ left: `${Math.min(80, (hovered.slotX / WIDTH) * 100)}%` }"
        data-testid="knx-bus-trend-tooltip"
      >
        <div class="font-medium">{{ fmtChartLabel(hovered.bucket.bucket_start) }}</div>
        <div>{{ t('knxHealth.trend.logical') }}: {{ hovered.bucket.logical_in }}</div>
        <div>{{ t('knxHealth.trend.repeated') }}: {{ hovered.bucket.repeated_in }}</div>
        <div>{{ t('knxHealth.trend.own') }}: {{ hovered.bucket.frames_out }}</div>
      </div>
      <div class="mt-1 flex justify-between text-[10px] text-slate-500 dark:text-slate-400">
        <span>{{ fmtChartLabel(bars[0].bucket.bucket_start) }}</span>
        <span>{{ fmtChartLabel(bars[bars.length - 1].bucket.bucket_start) }}</span>
      </div>
    </div>
    <details v-if="bars.length" class="mt-2 text-xs text-slate-600 dark:text-slate-300">
      <summary class="cursor-pointer text-slate-500 dark:text-slate-400">{{ t('knxHealth.trend.table') }}</summary>
      <table class="mt-1 w-full text-left" data-testid="knx-bus-trend-table">
        <thead class="text-slate-500 dark:text-slate-400">
          <tr>
            <th class="py-0.5">{{ t('knxHealth.trend.minute') }}</th>
            <th>{{ t('knxHealth.trend.logical') }}</th>
            <th>{{ t('knxHealth.trend.repeated') }}</th>
            <th>{{ t('knxHealth.trend.own') }}</th>
            <th>{{ t('knxHealth.trend.errors') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="bucket in buckets" :key="bucket.bucket_start">
            <td class="py-0.5">{{ fmtChartLabel(bucket.bucket_start) }}</td>
            <td>{{ bucket.logical_in }}</td>
            <td>{{ bucket.repeated_in }}</td>
            <td>{{ bucket.frames_out }}</td>
            <td>{{ bucket.confirmation_errors + bucket.confirmation_timeouts + bucket.parse_errors }}</td>
          </tr>
        </tbody>
      </table>
    </details>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTz } from '@/composables/useTz'

const props = defineProps({
  buckets: { type: Array, default: () => [] },
})

const { t } = useI18n()
const { fmtChartLabel } = useTz()

const WIDTH = 600
const HEIGHT = 160
const PLOT_TOP = 8
const PLOT_BOTTOM = 156
const GAP = 2

const hovered = ref(null)

const maxValue = computed(() => Math.max(1, ...props.buckets.map((bucket) => (bucket.logical_in || 0) + (bucket.repeated_in || 0))))

const bars = computed(() => {
  const count = props.buckets.length
  if (!count) return []
  const slotWidth = WIDTH / count
  const width = Math.max(1, slotWidth - GAP)
  const scale = (PLOT_BOTTOM - PLOT_TOP - GAP) / maxValue.value
  return props.buckets.map((bucket, index) => ({
    key: bucket.bucket_start,
    index,
    bucket,
    slotX: index * slotWidth,
    slotWidth,
    x: index * slotWidth + GAP / 2,
    width,
    logicalHeight: (bucket.logical_in || 0) * scale,
    repeatedHeight: (bucket.repeated_in || 0) * scale,
  }))
})
</script>

<style scoped>
.viz-root {
  --series-1: #257de0;
  --series-2: #f47230;
  --axis: #cbd5e1;
}
:global(.dark .viz-root) {
  --series-1: #338ced;
  --series-2: #e76624;
  --axis: #475569;
}
.axis {
  stroke: var(--axis);
  stroke-width: 1;
}
.grid {
  stroke: var(--axis);
  stroke-width: 1;
  stroke-dasharray: 2 4;
  opacity: 0.6;
}
.legend-swatch {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
}
</style>
