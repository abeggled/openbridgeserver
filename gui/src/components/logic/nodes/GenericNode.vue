<template>
  <div class="gn-root" @mouseenter="hovered = true" @mouseleave="hovered = false">

    <!-- Input handles (LEFT) — z-index via inline style -->
    <Handle
      v-for="(inp, i) in def.inputs" :key="'in-' + inp.id"
      type="target" :id="inp.id" :position="Position.Left"
      :style="hStyle(i, def.inputs.length)"
    />

    <!-- Card — height controlled so handles align with rows.
         The category tint rides on top of the opaque theme surface via
         `--node-tint` (see `.logic-node-surface` in style.css) so the canvas
         raster cannot show through the block body. -->
    <div class="gn-card logic-node-surface"
         :style="{ borderTopColor: def.color, '--node-tint': cardTint, minHeight: cardH + 'px', width: cardWidthPx + 'px' }">

      <div class="gn-header" :style="{ background: def.color + '28' }">
        <NodeTitleEditor
          :value="customLabel"
          :fallback="def.label"
          :editable="auth.isAdmin && canvasEditable"
          :title-class="['gn-title', customLabel && 'gn-title--custom']"
          @rename="renameNode"
        />
        <button v-if="canvasEditable" class="gn-del nodrag" :style="{ visibility: hovered ? 'visible' : 'hidden' }" @click.stop="remove">✕</button>
      </div>

      <div class="gn-body">
        <div v-if="summary" class="gn-summary" :title="summary">{{ summary }}</div>

        <!-- Port rows — height matches handle spacing -->
        <div class="gn-ports-rows">
          <div
            v-for="r in portRows" :key="r"
            class="gn-port-row"
            :style="{ height: PORT_H + 'px' }"
          >
            <!-- Input label — clickable negation toggle for gate nodes -->
            <button
              v-if="(isGateNode || isBinaryStatsNode) && def.inputs[r]"
              class="gn-port-negate nodrag"
              :class="{ 'gn-port-negate--active': !!data[`negate_${def.inputs[r].id}`] }"
              :title="$t('logic.negatePort', { id: def.inputs[r].id })"
              @click.stop="toggleNegate(def.inputs[r].id)"
            >{{ data[`negate_${def.inputs[r].id}`] ? `¬${def.inputs[r].label}` : def.inputs[r].label }}</button>
            <span v-else class="gn-port-left">{{ def.inputs[r]?.label }}</span>

            <!-- Output label — clickable negation toggle for gate nodes (only on last row) -->
            <button
              v-if="isGateNode && def.outputs[r]"
              class="gn-port-negate gn-port-negate--right nodrag"
              :class="{ 'gn-port-negate--active': !!data.negate_out }"
              :title="$t('logic.negateOutput')"
              @click.stop="toggleNegate('out')"
            >{{ data.negate_out ? `¬${def.outputs[r].label}` : def.outputs[r].label }}</button>
            <span v-else class="gn-port-right">{{ def.outputs[r]?.label }}</span>
          </div>
        </div>
      </div>
      <div v-if="data._dbg" class="gn-debug" :title="data._dbg_title || data._dbg" data-testid="debug-band">{{ data._dbg }}</div>
    </div>

    <!-- Output handles (RIGHT) -->
    <Handle
      v-for="(out, i) in def.outputs" :key="'out-' + out.id"
      type="source" :id="out.id" :position="Position.Right"
      :style="hStyle(i, def.outputs.length)"
      class="gn-out"
    />

  </div>
</template>

<script setup>
import { coercedValueText } from '@/utils/logicTypedValue'
import { ref, computed } from 'vue'
import { Handle, Position, useVueFlow } from '@vue-flow/core'
import { useI18n } from 'vue-i18n'
import { nodeTint } from '@/utils/logicNodeSurface'
import { binaryStatsInputCount } from '@/utils/binaryStatsInputCount'
import { HEMS_DIAGNOSTICS, hemsConsumerName, hemsConsumers, hemsInputPorts } from '@/utils/logicHemsOutputs'
import { mathRules, mathRulesInputCount, mathRulesInputPorts } from '@/utils/logicMathRules'
import NodeTitleEditor from '@/components/logic/NodeTitleEditor.vue'
import { useAuthStore } from '@/stores/auth'
import { useCanvasEditable } from '@/components/logic/nodes/canvasEditable'

const { updateNodeData } = useVueFlow()
// Card edits (delete, title, and per card negation/resize) pause while the
// editor holds the canvas read-only (a sheet is loading or being swapped).
const canvasEditable = useCanvasEditable()
const { t, te } = useI18n()

const props = defineProps({
  id:   { type: String, required: true },
  type: { type: String, required: true },
  data: { type: Object, default: () => ({}) },
})

function parseRowList(raw) {
  if (Array.isArray(raw)) {
    return raw.filter(row => row && typeof row === 'object' && !Array.isArray(row))
  }
  if (typeof raw !== 'string') return []
  try {
    const parsed = JSON.parse(raw || '[]')
    return Array.isArray(parsed)
      ? parsed.filter(row => row && typeof row === 'object' && !Array.isArray(row))
      : []
  } catch (_) {
    return []
  }
}

// ── Node definitions ───────────────────────────────────────────────────────
const NODE_DEFS = computed(() => ({
  const_value:  { label: 'Festwert',    color: '#475569', inputs: [],                                                                                                  outputs: [{id:'value',      label:t('logic.ports.value')}]       },
  and:          { label: 'AND',         color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}],         outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  or:           { label: 'OR',          color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}],         outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  not:          { label: 'NOT',         color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})}],                                                      outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  xor:          { label: 'XOR',         color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}],         outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  binary_stats: { label: t('logic.nodeTypes.binary_stats'), color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}], outputs: [{id:'count_true',label:t('logic.portLabels.countTrue')},{id:'count_false',label:t('logic.portLabels.countFalse')},{id:'majority_true',label:t('logic.portLabels.majorityTrue')},{id:'total',label:t('logic.portLabels.total')},{id:'percent_true',label:t('logic.portLabels.percentTrue')},{id:'tie',label:t('logic.portLabels.tie')},{id:'threshold_reached',label:t('logic.portLabels.thresholdReached')}] },
  merge:        { label: 'Klemme',      color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}],         outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  gate:         { label: 'TOR',         color: '#1d4ed8', inputs: [{id:'in',label:t('logic.ports.input')},{id:'enable',label:t('logic.ports.enable')}],                 outputs: [{id:'out',        label:t('logic.ports.output')}]      },
  memory:       { label: 'Speicher',    color: '#1d4ed8', inputs: [{id:'in',label:t('logic.ports.input')},{id:'reset',label:t('logic.ports.reset')}],                  outputs: [{id:'out',        label:t('logic.ports.output')}]      },
  change_filter:{ label: t('logic.nodeTypes.change_filter'), color: '#1d4ed8', inputs: [{id:'in',label:t('logic.ports.input')}],                                        outputs: [{id:'out',label:t('logic.ports.output')},{id:'changed',label:t('logic.ports.changed')}] },
  edge_detect:  { label: t('logic.nodeTypes.edge_detect'), color: '#1d4ed8', inputs: [{id:'in',label:t('logic.ports.input')},{id:'reset',label:t('logic.ports.reset')}], outputs: [{id:'out',label:t('logic.ports.output')},{id:'rising',label:t('logic.ports.rising')},{id:'falling',label:t('logic.ports.falling')}] },
  compare:      { label: 'Vergleich',   color: '#1d4ed8', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}],         outputs: [{id:'out',        label:t('logic.portLabels.resultShort')}] },
  hysteresis:   { label: 'Hysterese',   color: '#1d4ed8', inputs: [{id:'value',label:t('logic.ports.value')}],                                                         outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  decision:     { label: 'Entscheidung', color: '#1d4ed8', inputs: [{id:'value',label:t('logic.ports.value')}],                                                         outputs: [{id:'out_1',label:t('logic.nodeConfig.decision.defaultOutput', { n: 1 })},{id:'out_2',label:t('logic.nodeConfig.decision.defaultOutput', { n: 2 })}] },
  value_mapping:{ label: 'Zuordnung',    color: '#1d4ed8', inputs: [{id:'value',label:t('logic.ports.value')}],                                                         outputs: [{id:'result',     label:t('logic.portLabels.resultShort')}] },
  math_formula: { label: 'Formel',      color: '#7c3aed', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})}],          outputs: [{id:'result',     label:t('logic.portLabels.resultShort')}] },
  math_map:     { label: 'Skalieren',   color: '#7c3aed', inputs: [{id:'value',label:t('logic.ports.value')}],                                                         outputs: [{id:'result',     label:t('logic.portLabels.resultShort')}] },
  timer_delay:  { label: 'Verzögerung', color: '#b45309', inputs: [{id:'trigger',label:t('logic.ports.trigger')}],                                                     outputs: [{id:'trigger',    label:t('logic.ports.trigger')}]     },
  timer_pulse:  { label: 'Impuls',      color: '#b45309', inputs: [{id:'trigger',label:t('logic.ports.trigger')}],                                                     outputs: [{id:'out',        label:t('logic.ports.out')}]         },
  countdown: { label: t('logic.nodeTypes.countdown'), color: '#b45309', inputs: [
    {id:'start',label:t('logic.portLabels.countdown.start')},
    {id:'hours',label:t('logic.portLabels.countdown.hours')},
    {id:'minutes',label:t('logic.portLabels.countdown.minutes')},
    {id:'seconds',label:t('logic.portLabels.countdown.seconds')},
    {id:'stop',label:t('logic.portLabels.countdown.stop')},
    {id:'pause',label:t('logic.portLabels.countdown.pause')},
    {id:'default_text',label:t('logic.portLabels.countdown.default_text')},
  ], outputs: [
    {id:'hours',label:t('logic.portLabels.countdown.hours')},
    {id:'minutes',label:t('logic.portLabels.countdown.minutes')},
    {id:'seconds',label:t('logic.portLabels.countdown.seconds')},
    {id:'text',label:t('logic.portLabels.countdown.text')},
    {id:'remaining_s',label:t('logic.portLabels.countdown.remaining_s')},
    {id:'percent',label:t('logic.portLabels.countdown.percent')},
    {id:'running',label:t('logic.portLabels.countdown.running')},
    {id:'finished',label:t('logic.portLabels.countdown.finished')},
    {id:'aborted',label:t('logic.portLabels.countdown.aborted')},
  ] },
  value_sequence: { label: t('logic.nodeTypes.value_sequence'), color: '#b45309', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'condition',label:t('logic.ports.condition')}], outputs: [] },
  timer_cron:   { label: 'Trigger',     color: '#b45309', inputs: [],                                                                                                  outputs: [{id:'trigger',    label:t('logic.ports.trigger')}]     },
  datetime:     { label: t('logic.nodeTypes.datetime'), color: '#b45309', inputs: [], outputs: [
    {id:'date',label:t('logic.ports.date')},
    {id:'time',label:t('logic.ports.time')},
    {id:'custom',label:t('logic.ports.custom')},
    {id:'unix_s',label:t('logic.ports.unix_s')},
  ] },
  mcp_tool:     { label: 'MCP Tool',    color: '#0e7490', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'input',label:t('logic.ports.input')}],            outputs: [{id:'result',     label:t('logic.portLabels.resultShort')},{id:'done',label:t('logic.ports.done')}] },
  python_script:{ label: 'Python',      color: '#be185d', inputs: [{id:'in1',label:t('logic.ports.in_n',{n:1})},{id:'in2',label:t('logic.ports.in_n',{n:2})},{id:'in3',label:t('logic.ports.in_n',{n:3})}], outputs: [{id:'result',label:t('logic.portLabels.resultShort')}] },
  // Astro
  astro_sun:          { label: 'Astro Sonne',    color: '#d97706', inputs: [],                                                                                          outputs: [{id:'sunrise',    label:t('logic.portLabels.sunrise')},{id:'sunset',label:t('logic.portLabels.sunset')},{id:'is_day',label:t('logic.portLabels.isDay')}] },
  // Math (extended)
  clamp:              { label: 'Begrenzer',      color: '#7c3aed', inputs: [{id:'value',label:t('logic.ports.value')}],                                                 outputs: [{id:'result',     label:t('logic.portLabels.resultShort')}] },
  random_value:       { label: 'Zufallswert',    color: '#7c3aed', inputs: [{id:'trigger',label:t('logic.ports.trigger')}],                                            outputs: [{id:'value',      label:t('logic.ports.value')}]       },
  statistics:         { label: 'Statistik',      color: '#7c3aed', inputs: [{id:'value',label:t('logic.ports.value')},{id:'reset',label:t('logic.ports.reset')}],       outputs: [{id:'min',label:t('logic.ports.min')},{id:'max',label:t('logic.ports.max')},{id:'avg',label:t('logic.ports.avg')},{id:'count',label:t('logic.ports.count')}] },
  heating_circuit:    { label: 'Sommer/Winter',  color: '#7c3aed', inputs: [{id:'value',label:t('logic.portLabels.tempC')}],                                            outputs: [{id:'heating_mode',label:t('logic.portLabels.heizmode')},{id:'daily_avg',label:t('logic.portLabels.dailyAvg')},{id:'monthly_avg',label:t('logic.portLabels.monthlyAvg')},{id:'t1',label:t('logic.portLabels.tDebug',{n:1})},{id:'t2',label:t('logic.portLabels.tDebug',{n:2})},{id:'t3',label:t('logic.portLabels.tDebug',{n:3})}] },
  min_max_tracker:    { label: 'Min/Max',        color: '#7c3aed', inputs: [{id:'value',label:t('logic.ports.value')}],                                                 outputs: [{id:'min_daily',label:t('logic.portLabels.minDaily')},{id:'max_daily',label:t('logic.portLabels.maxDaily')},{id:'min_weekly',label:t('logic.portLabels.minWeekly')},{id:'max_weekly',label:t('logic.portLabels.maxWeekly')},{id:'min_monthly',label:t('logic.portLabels.minMonthly')},{id:'max_monthly',label:t('logic.portLabels.maxMonthly')},{id:'min_yearly',label:t('logic.portLabels.minYearly')},{id:'max_yearly',label:t('logic.portLabels.maxYearly')},{id:'min_abs',label:t('logic.portLabels.minAbs')},{id:'max_abs',label:t('logic.portLabels.maxAbs')}] },
  consumption_counter:{ label: 'Verbrauch',      color: '#7c3aed', inputs: [{id:'value',label:t('logic.portLabels.counter')}],                                          outputs: [{id:'daily',label:t('logic.portLabels.daily')},{id:'weekly',label:t('logic.portLabels.weekly')},{id:'monthly',label:t('logic.portLabels.monthly')},{id:'yearly',label:t('logic.portLabels.yearly')},{id:'prev_daily',label:t('logic.portLabels.prevDaily')},{id:'prev_weekly',label:t('logic.portLabels.prevWeekly')},{id:'prev_monthly',label:t('logic.portLabels.prevMonthly')},{id:'prev_yearly',label:t('logic.portLabels.prevYearly')}] },
  // Timer (extended)
  operating_hours:    { label: 'Betriebsstd.',   color: '#b45309', inputs: [{id:'active',label:t('logic.ports.active')},{id:'reset',label:t('logic.ports.reset')}],     outputs: [{id:'hours',      label:t('logic.ports.hours')}]       },
  // sensor_watchdog: fully dynamic in_N/out_N (see the `def` computed below) —
  // this base entry is only the pre-config-load fallback.
  sensor_watchdog:    { label: t('logic.nodeTypes.sensor_watchdog'), color: '#b45309',
    inputs: [
      {id:'in_1',        label:t('logic.ports.in_n',{n:1})},
      {id:'in_1_changed',label:t('logic.ports.in_n_changed',{n:1})},
    ],
    outputs: [
      {id:'out_1',        label:t('logic.ports.out_n',{n:1})},
      {id:'fault_text',   label:t('logic.portLabels.faultText')},
      {id:'fault_trigger',label:t('logic.portLabels.faultTrigger')},
    ]
  },
  // HEMS — hems_surplus: ports are generated from the grid mode and the consumer
  // list (see the `def` computed below); this entry is the pre-config-load fallback.
  hems_surplus:       { label: t('logic.nodeTypes.hems_surplus'), color: '#0d9488',
    inputs: [{id:'grid',label:t('logic.portLabels.hems.grid')}],
    outputs: [{id:'status',label:t('logic.portLabels.hems.status')}]
  },
  // Notification
  notify_message:     { label: 'Benachrichtigung', color: '#e11d48', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'message',label:t('logic.ports.message')},{id:'url',label:t('logic.portLabels.url')},{id:'url_title',label:t('logic.portLabels.urlTitle')},{id:'image_url',label:t('logic.portLabels.imageUrl')}], outputs: [{id:'sent',label:t('logic.ports.sent')}] },
  notify_pushover:    { label: 'Pushover',       color: '#e11d48', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'message',label:t('logic.ports.message')},{id:'url',label:'URL'},{id:'url_title',label:t('logic.portLabels.urlTitle')},{id:'image_url',label:t('logic.portLabels.imageUrl')}], outputs: [{id:'sent',label:t('logic.ports.sent')}] },
  notify_sms:         { label: 'SMS (seven.io)', color: '#e11d48', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'message',label:t('logic.ports.message')}], outputs: [{id:'sent',     label:t('logic.ports.sent')}]        },
  // alarm_ack (#1588): repeated report until acknowledged
  alarm_ack:          { label: t('logic.nodeTypes.alarm_ack'), color: '#e11d48', inputs: [{id:'alarm',label:t('logic.portLabels.alarmAck.alarm')},{id:'ack',label:t('logic.portLabels.alarmAck.ack')},{id:'message',label:t('logic.ports.message')},{id:'interval',label:t('logic.portLabels.alarmAck.interval')}], outputs: [{id:'notify',label:t('logic.portLabels.alarmAck.notify')},{id:'text',label:t('logic.ports.text')},{id:'active',label:t('logic.ports.active')},{id:'unacked',label:t('logic.portLabels.alarmAck.unacked')},{id:'count',label:t('logic.portLabels.alarmAck.count')},{id:'acked',label:t('logic.portLabels.alarmAck.acked')}] },
  message_archive:    { label: t('logic.nodeTypes.message_archive'), color: '#2563eb', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'message',label:t('logic.ports.message')},{id:'title',label:t('logic.portLabels.title')}], outputs: [{id:'stored', label:t('logic.ports.stored')}] },
  wake_on_lan:        { label: 'Wake on LAN',    color: '#e11d48', inputs: [{id:'trigger',label:t('logic.ports.trigger')}],                                              outputs: [{id:'sent',     label:t('logic.ports.sent')}]        },
  host_check:         { label: t('logic.nodeTypes.host_check'), color: '#0369a1', inputs: [{id:'trigger',label:t('logic.ports.trigger')}],                                              outputs: [{id:'reachable',label:t('logic.portLabels.reachable')},{id:'latency_ms',label:t('logic.portLabels.latencyMs')}] },
  // Math — math_rules (in1..inN from input_count)
  math_rules: { label: t('logic.nodeTypes.math_rules'), color: '#7c3aed', inputs: [], outputs: [{id:'result',label:t('logic.ports.result')}] },
  // Math — avg_multi (dynamic inputs, fixed outputs)
  avg_multi: { label: 'Mittelwert', color: '#7c3aed',
    inputs: [{id:'in_1',label:t('logic.ports.in_n',{n:1})},{id:'in_2',label:t('logic.ports.in_n',{n:2})}],
    outputs: [
      {id:'avg',      label:t('logic.portLabels.avgNow')},
      {id:'avg_1m',   label:t('logic.portLabels.avg1m')},
      {id:'avg_1h',   label:t('logic.portLabels.avg1h')},
      {id:'avg_1d',   label:t('logic.portLabels.avg1d')},
      {id:'avg_7d',   label:t('logic.portLabels.avg7d')},
      {id:'avg_14d',  label:t('logic.portLabels.avg14d')},
      {id:'avg_30d',  label:t('logic.portLabels.avg30d')},
      {id:'avg_180d', label:t('logic.portLabels.avg180d')},
      {id:'avg_365d', label:t('logic.portLabels.avg365d')},
    ]
  },
  // String
  string_concat:      { label: 'String Verketten', color: '#0891b2', inputs: [{id:'in_1',label:'1'},{id:'in_2',label:'2'}], outputs: [{id:'result',label:t('logic.ports.result')}] },
  string_replace:     { label: 'String Suchen/Ersetzen', color: '#0891b2', inputs: [{id:'text',label:t('logic.ports.text')}], outputs: [{id:'result',label:t('logic.ports.result')}] },
  // Integration
  api_client:         { label: 'API Client',     color: '#0e7490', inputs: [{id:'trigger',label:t('logic.ports.trigger')},{id:'body',label:t('logic.ports.body')}],     outputs: [{id:'response',   label:t('logic.ports.response')},{id:'status',label:t('logic.ports.status')},{id:'success',label:t('logic.ports.success')}] },
  json_extractor:     { label: 'JSON Extraktor',     color: '#0369a1', inputs: [{id:'data',label:t('logic.ports.data')}], outputs: [{id:'value',label:t('logic.ports.value')}] },
  xml_extractor:      { label: 'XML Extraktor',      color: '#0369a1', inputs: [{id:'data',label:t('logic.ports.data')}], outputs: [{id:'value',label:t('logic.ports.value')}] },
  substring_extractor:{ label: 'Substring / RegEx',  color: '#0369a1', inputs: [{id:'data',label:t('logic.ports.data')}], outputs: [{id:'value',label:t('logic.ports.value')}] },
  ical:               { label: 'iCalendar',          color: '#0369a1', inputs: [], outputs: [{id:'raw', label:t('logic.ports.raw')}] },
}))

// ── Gate helpers ───────────────────────────────────────────────────────────
const isGateNode = computed(() =>
  props.type === 'and' || props.type === 'or' || props.type === 'xor'
)
// merge shares and/or/xor's dynamic in1..inN port generation, but its inputs
// are plain values (not booleans) — kept separate from isGateNode so the
// per-port negation toggles (boolean-only) never render for it.
const isMergeNode = computed(() => props.type === 'merge')
// binary_stats takes the gates' dynamic in1..inN inputs and per-input negation,
// but has its own output ports and no output negation.
const isBinaryStatsNode = computed(() => props.type === 'binary_stats')

// ── Computed def — expands gate + string_concat inputs dynamically
const def = computed(() => {
  const base = NODE_DEFS.value[props.type] ?? { label: props.type, color: '#475569', inputs: [], outputs: [] }
  const label = te(`logic.nodeTypes.${props.type}`) ? t(`logic.nodeTypes.${props.type}`) : base.label
  if (isGateNode.value || isMergeNode.value || isBinaryStatsNode.value) {
    const count = isBinaryStatsNode.value
      ? binaryStatsInputCount(props.data?.input_count)
      : Math.max(2, Math.min(30, Number(props.data?.input_count) || 2))
    const inputs = Array.from({ length: count }, (_, i) => ({
      id:    `in${i + 1}`,
      label: t('logic.ports.in_n', { n: i + 1 }),
    }))
    if (isBinaryStatsNode.value) return { ...base, label, inputs }
    return { ...base, label, inputs, outputs: [{ id: 'out', label: t('logic.ports.out') }] }
  }
  if (props.type === 'string_concat') {
    const count = Math.max(2, Math.min(20, Number(props.data?.count) || 2))
    const inputs = Array.from({ length: count }, (_, i) => ({
      id:    `in_${i + 1}`,
      label: String(i + 1),
    }))
    return { ...base, label, inputs, outputs: [{ id: 'result', label: t('logic.ports.result') }] }
  }
  if (props.type === 'math_rules') {
    return { ...base, label, inputs: mathRulesInputPorts(props.data, t) }
  }
  if (props.type === 'avg_multi') {
    const count = Math.max(2, Math.min(20, Number(props.data?.input_count) || 2))
    const inputs = Array.from({ length: count }, (_, i) => ({
      id:    `in_${i + 1}`,
      label: t('logic.ports.in_n', { n: i + 1 }),
    }))
    return { ...base, label, inputs }
  }
  if (props.type === 'sensor_watchdog') {
    const rows = parseRowList(props.data?.inputs)
    const count = Math.max(1, Math.min(10, rows.length || 1))
    const inputs = []
    const outputs = []
    for (let i = 0; i < count; i++) {
      const rowLabel = rows[i]?.label
      inputs.push({ id: `in_${i + 1}`, label: rowLabel || t('logic.ports.in_n', { n: i + 1 }) })
      inputs.push({ id: `in_${i + 1}_changed`, label: rowLabel ? `${rowLabel}: ${t('logic.ports.changed')}` : t('logic.ports.in_n_changed', { n: i + 1 }) })
      outputs.push({ id: `out_${i + 1}`, label: rowLabel || t('logic.ports.out_n', { n: i + 1 }) })
    }
    outputs.push(
      { id: 'fault_text',    label: t('logic.portLabels.faultText') },
      { id: 'fault_trigger', label: t('logic.portLabels.faultTrigger') },
    )
    return { ...base, label, inputs, outputs }
  }
  if (props.type === 'hems_surplus') {
    const d = props.data
    const inputs = hemsInputPorts(d, t)
    const outputs = []
    hemsConsumers(d.consumers).forEach((c, i) => {
      const name = hemsConsumerName(c, i, t)
      outputs.push(
        { id: `c_${c.id}`, label: name },
        { id: `c_${c.id}_status`, label: `${name}: ${t('logic.portLabels.hems.status')}` },
      )
    })
    for (const k of HEMS_DIAGNOSTICS) {
      outputs.push({ id: k, label: t(`logic.portLabels.hems.${k}`) })
    }
    return { ...base, label, inputs, outputs }
  }
  if (props.type === 'ical') {
    const filterCount = Math.max(0, Math.min(20, Number(props.data?.filter_count) || 0))
    let filters = []
    try { filters = JSON.parse(props.data?.filters || '[]') } catch (_) { filters = [] }
    const outputs = [{ id: 'raw', label: t('logic.ports.raw') }]
    for (let i = 0; i < filterCount; i++) {
      const fname = (Array.isArray(filters) && filters[i]?.name) ? filters[i].name : `F${i + 1}`
      const lArr  = `${fname}: ${t('logic.portLabels.icalArray')}`
      const lDate = `${fname}: ${t('logic.portLabels.icalDate')}`
      const lTom  = `${fname}: ${t('logic.portLabels.icalTomorrow')}`
      const lTod  = `${fname}: ${t('logic.portLabels.icalToday')}`
      outputs.push(
        { id: `f${i}_array`,     label: lArr  },
        { id: `f${i}_next_date`, label: lDate },
        { id: `f${i}_tomorrow`,  label: lTom  },
        { id: `f${i}_today`,     label: lTod  },
      )
    }
    return { ...base, label, outputs }
  }
  if (props.type === 'decision') {
    let conditions = parseRowList(props.data?.conditions)
    if (conditions.length === 0) {
      conditions = [
        { handle: 'out_1', name: t('logic.nodeConfig.decision.defaultOutput', { n: 1 }) },
        { handle: 'out_2', name: t('logic.nodeConfig.decision.defaultOutput', { n: 2 }) },
      ]
    }
    const outputs = conditions.map((entry, i) => ({
      id:    entry?.handle || `out_${i + 1}`,
      label: entry?.name || t('logic.nodeConfig.decision.defaultOutput', { n: i + 1 }),
    }))
    return { ...base, label, outputs }
  }
  if (props.type === 'edge_detect') {
    // Only render the handles this configuration can actually drive, so the
    // block states what it emits. "out" is shared by both directions, so it
    // survives as long as *either* direction still sends a value.
    const rising  = props.data?.on_rising  ?? 'value'
    const falling = props.data?.on_falling ?? 'value'
    // Mirror the executor: only 'off' and 'trigger' withhold the value; every
    // other setting — including an imported or future one — sends. Testing for
    // the literal 'value' would hide a handle the runtime actually drives.
    const sends = action => action !== 'off' && action !== 'trigger'
    const outputs = []
    if (sends(rising) || sends(falling)) outputs.push({ id: 'out', label: t('logic.ports.output') })
    if (rising  !== 'off') outputs.push({ id: 'rising',  label: t('logic.ports.rising') })
    if (falling !== 'off') outputs.push({ id: 'falling', label: t('logic.ports.falling') })
    return { ...base, label, outputs }
  }
  if (props.type === 'json_extractor') {
    let pathList = []
    try { pathList = JSON.parse(props.data?.json_paths || '[]') } catch (_) { pathList = [] }
    if (Array.isArray(pathList) && pathList.length > 0) {
      const outputs = pathList.map((entry, i) => ({
        id:    `out_${i + 1}`,
        label: (entry?.label || t('logic.nodeConfig.extractor.valueN', { n: i + 1 })),
      }))
      return { ...base, label, outputs }
    }
    return { ...base, label }
  }
  if (props.type === 'xml_extractor') {
    let pathList = []
    try { pathList = JSON.parse(props.data?.xml_paths || '[]') } catch (_) { pathList = [] }
    if (Array.isArray(pathList) && pathList.length > 0) {
      const outputs = pathList.map((entry, i) => ({
        id:    `out_${i + 1}`,
        label: (entry?.label || t('logic.nodeConfig.extractor.valueN', { n: i + 1 })),
      }))
      return { ...base, label, outputs }
    }
    return { ...base, label }
  }
  return { ...base, label }
})

// Category tint painted over the opaque card surface (issue #1074)
const cardTint = computed(() => nodeTint(def.value.color))

// ── User-defined block name (issue #1157) ──────────────────────────────────
// Kept in `data.label`, separate from the generated node id, so edges and
// references keep addressing the block by id.
const customLabel = computed(() => String(props.data?.label ?? '').trim())
function renameNode(label) { updateNodeData(props.id, { label }) }
// Only admins can save a sheet, so offering the inline field to a read-only
// viewer would silently discard whatever they typed.
const auth = useAuthStore()

// ── Inline negation toggle (AND / OR / XOR / binary_stats) ─────
function toggleNegate(portId) {
  if (!canvasEditable.value) return
  const key = `negate_${portId}`
  updateNodeData(props.id, { [key]: !props.data[key] })
}

// ── Config summary ─────────────────────────────────────────────────────────
const summary = computed(() => {
  const d = props.data
  if (props.type === 'const_value')  return `${d.data_type ?? 'number'} = ${d.value ?? '0'}`
  if (props.type === 'compare')      return `A ${d.operator ?? '>'} B`
  if (props.type === 'hysteresis')   return `ON≥${d.threshold_on ?? 25}  OFF≤${d.threshold_off ?? 20}`
  if (props.type === 'memory')       return `${d.data_type ?? 'auto'} · ${d.initial_value ?? '—'}`
  if (props.type === 'decision') {
    const conditions = parseRowList(d.conditions)
    return t('logic.summary.rules', { n: conditions.length || 2 })
  }
  if (props.type === 'value_mapping') {
    const rules = parseRowList(d.rules)
    const type = d.output_type || 'string'
    return `${type} · ${t('logic.summary.rules', { n: rules.length || 2 })}`
  }
  if (props.type === 'edge_detect') {
    // "↑ <rising>  ↓ <falling>", one part per edge direction.
    // A boolean edge value is stored as the literal "true"/"false"; show it in
    // the viewer's language instead of raw English on the block card.
    // The executor reads every one of these as d.get(key, <default>), so only
    // an ABSENT key takes the default — an explicit JSON null is a configured
    // value it coerces (and _to_bool(None) is False). `??` cannot express that.
    const configured = (key, fallback) => (key in d ? d[key] : fallback)
    // The shared rule decides everything; only the boolean labels are local,
    // because the card shows them in the viewer's language while the panel
    // uses the stored 'true'/'false' as option values.
    const edgeValue = (text, dataType) => {
      const coerced = coercedValueText(text, dataType)
      if (dataType !== 'bool') return coerced
      return coerced === 'false'
        ? t('logic.nodeConfig.common.boolFalse')
        : t('logic.nodeConfig.common.boolTrue')
    }
    // A direction set to trigger-only shows an em dash instead of a value;
    // one set to off is left out of the summary entirely.
    const edgePart = (arrow, action, valueKey, fallback) => {
      if (action === 'off') return null
      const value = edgeValue(configured(valueKey, fallback), configured('data_type', 'bool'))
      return `${arrow} ${action === 'trigger' ? '\u2014' : value}`
    }
    const parts = [
      edgePart('\u2191', configured('on_rising',  'value'), 'value_rising',  'true'),
      edgePart('\u2193', configured('on_falling', 'value'), 'value_falling', 'false'),
    ].filter(Boolean)
    return parts.join('  ')
  }
  if (props.type === 'math_formula') return d.formula || 'a + b'
  if (props.type === 'math_rules') {
    return `${t('logic.summary.inputs', { n: mathRulesInputCount(d.input_count) })} · ${t('logic.summary.rules', { n: mathRules(d.rules).length })}`
  }
  if (props.type === 'math_map')     return `[${d.in_min ?? 0}‒${d.in_max ?? 100}] → [${d.out_min ?? 0}‒${d.out_max ?? 1}]`
  if (props.type === 'timer_delay')  return `${d.delay_s ?? 1} s`
  if (props.type === 'timer_pulse')  return `${d.duration_s ?? 1} s`
  if (props.type === 'countdown') {
    const policy = d.restart_policy ?? 'restart'
    const key = `logic.nodeConfig.countdown.restart_policyOptions.${policy}`
    return te(key) ? t(key) : policy
  }
  if (props.type === 'value_sequence') {
    const mode = d.run_mode || 'once'
    const key = `logic.nodeConfig.value_sequence.modes.${mode}`
    return t('logic.summary.sequence', { n: parseRowList(d.steps).length, mode: te(key) ? t(key) : mode })
  }
  if (props.type === 'timer_cron')   return d.cron || '0 7 * * *'
  if (props.type === 'datetime')     return d.custom_format || 'EEEE, MMMM d, yyyy HH:mm:ss'
  if (props.type === 'mcp_tool')     return d.tool_name || '—'
  if (props.type === 'astro_sun')       return `${d.latitude ?? 47.37}° N  ${d.longitude ?? 8.54}° E`
  if (props.type === 'clamp')           return `[${d.min ?? 0} … ${d.max ?? 100}]`
  if (props.type === 'random_value')    return `${d.data_type ?? 'int'}  [${d.min ?? 0} … ${d.max ?? 100}]`
  if (props.type === 'statistics')      return null
  if (props.type === 'operating_hours') return null
  if (props.type === 'notify_pushover')     return d.title || 'open bridge server'
  if (props.type === 'notify_sms')          return d.to || '—'
  if (props.type === 'wake_on_lan')         return d.mac_address || '—'
  if (props.type === 'host_check')          return d.host || '—'
  if (props.type === 'avg_multi') {
    const count = Math.max(2, Math.min(20, Number(d.input_count) || 2))
    return t('logic.summary.inputs', { n: count })
  }
  if (props.type === 'sensor_watchdog') {
    const rows = parseRowList(d.inputs)
    return t('logic.summary.inputs', { n: Math.max(1, Math.min(10, rows.length || 1)) })
  }
  if (props.type === 'hems_surplus') {
    return t('logic.summary.consumers', { n: hemsConsumers(d.consumers).length })
  }
  if (props.type === 'string_replace') {
    const rules = parseRowList(d.rules)
    const modes = new Set(rules.map(rule => (String(rule.mode ?? '').trim().toLowerCase() === 'regex' ? 'regex' : 'plain')))
    const mode = modes.size === 1 ? t(`logic.summary.replaceModes.${[...modes][0]}`) : null
    const label = t('logic.summary.rules', { n: rules.length })
    return mode ? `${label} · ${mode}` : label
  }
  if (props.type === 'string_concat') {
    const count = Math.max(2, Math.min(20, Number(d.count) || 2))
    const sep = d.separator != null && d.separator !== '' ? `"${String(d.separator).slice(0, 6)}"` : null
    return sep ? `${t('logic.summary.parts', { n: count })} · ${sep}` : t('logic.summary.parts', { n: count })
  }
  if (props.type === 'ical') {
    const count = Number(d.filter_count) || 0
    const url = (d.url || '—').replace(/^https?:\/\//, '').slice(0, 22)
    return `${url} · ${t('logic.summary.filters', { n: count })}`
  }
  if (props.type === 'api_client')          return `${d.method ?? 'GET'}  ${(d.url || '—').slice(0, 20)}`
  if (props.type === 'json_extractor') {
    let pathList = []
    try { pathList = JSON.parse(d.json_paths || '[]') } catch (_) { pathList = [] }
    if (Array.isArray(pathList) && pathList.length > 0) return `${pathList.length} Ausgänge`
    return d.json_path || '—'
  }
  if (props.type === 'xml_extractor') {
    let pathList = []
    try { pathList = JSON.parse(d.xml_paths || '[]') } catch (_) { pathList = [] }
    if (Array.isArray(pathList) && pathList.length > 0) return `${pathList.length} Ausgänge`
    return d.xml_path || '—'
  }
  if (props.type === 'substring_extractor') {
    const MODES = ['links_von', 'rechts_von', 'zwischen', 'ausschneiden', 'regex']
    const m = MODES.includes(d.mode) ? t(`logic.summary.modes.${d.mode}`) : (d.mode ?? '—')
    const hint = d.mode === 'regex' ? (d.pattern || '—') : d.mode === 'zwischen' ? `"${d.start_marker ?? ''}…${d.end_marker ?? ''}"` : d.mode === 'ausschneiden' ? `[${d.start ?? 0}:${d.length ?? -1}]` : (d.search || '—')
    return `${m}  ${hint}`
  }
  if (props.type === 'heating_circuit') {
    const thr = d.threshold_temp ?? d.temp_winter ?? 14
    const hys = d.hysteresis ?? (d.temp_winter != null && d.temp_summer != null ? d.temp_summer - d.temp_winter : 2)
    return `Grenze ${thr} °C  +${hys} °C`
  }
  if (props.type === 'min_max_tracker')     return null
  if (props.type === 'consumption_counter') return null
  if (props.type === 'gate') {
    const behavior = d.closed_behavior === 'default_value' ? `→ ${d.default_value ?? 0}` : t('logic.summary.hold')
    return d.negate_enable ? `${t('logic.summary.negateEnable')}  ${behavior}` : behavior
  }
  if (props.type === 'and' || props.type === 'or' || props.type === 'xor' || props.type === 'merge' || props.type === 'binary_stats') {
    const count = props.type === 'binary_stats'
      ? binaryStatsInputCount(props.data?.input_count)
      : Math.max(2, Math.min(30, Number(props.data?.input_count) || 2))
    return count > 2 ? t('logic.summary.inputs', { n: count }) : null
  }
  return null
})

// ── Layout constants ───────────────────────────────────────────────────────
const HEADER_H = 28   // px  header height
const SUMMARY_H = 20  // px  summary line height (only when present)
const PORT_H   = 22   // px  per port row height
const DEBUG_H  = 18   // px  debug value strip height (only when present)

const rowCount  = computed(() => Math.max(def.value.inputs.length, def.value.outputs.length, 1))
const summaryPx = computed(() => summary.value ? SUMMARY_H : 0)
const debugPx   = computed(() => props.data._dbg ? DEBUG_H : 0)
const cardH     = computed(() => HEADER_H + summaryPx.value + rowCount.value * PORT_H + debugPx.value + 8)

// ── Dynamic card width ──────────────────────────────────────────────────────
// The card used to be a fixed 130px for every block, which clips longer
// port labels (e.g. sensor_watchdog's "<label>: Geändert" input) instead of
// wrapping or eliding them — unreadable, not just cosmetically tight. Size
// the card to the widest row (left label + right label, since a row shows
// both side by side) and to the title, same canvas.measureText technique as
// the graph-name select width fix (LogicView.vue, issue #1171).
const CARD_MIN_W = 130
const CARD_MAX_W = 320
const ROW_PAD    = 20  // .gn-ports-rows left+right padding (10px each)
// canvas.measureText underestimates real DOM text layout for this font stack
// (fallback font resolution differs between the 2D context and CSS) — pad
// generously rather than chase an exact match, a few px of slack is cheap.
const ROW_GAP    = 30  // breathing room between left/right labels + slack
const TITLE_FONT = '700 11px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif'
const PORT_FONT  = '9px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif'
let _measureCtx // lazily created, reused across every node instance's computations
function measureTextPx(text, font) {
  if (_measureCtx === undefined) {
    _measureCtx = document.createElement('canvas').getContext('2d')
  }
  if (!_measureCtx) return 0
  _measureCtx.font = font
  return _measureCtx.measureText(text || '').width
}
const cardWidthPx = computed(() => {
  const titleText = (customLabel.value || def.value.label || '').toString()
  // .gn-title is uppercase for generated titles — measure what actually renders.
  let widest = measureTextPx(customLabel.value ? titleText : titleText.toUpperCase(), TITLE_FONT) + 34 // header padding + delete button
  const inputs  = def.value.inputs || []
  const outputs = def.value.outputs || []
  for (let r = 0; r < rowCount.value; r++) {
    const leftPx  = inputs[r]  ? measureTextPx(inputs[r].label, PORT_FONT)  : 0
    const rightPx = outputs[r] ? measureTextPx(outputs[r].label, PORT_FONT) : 0
    widest = Math.max(widest, leftPx + rightPx + ROW_GAP + ROW_PAD)
  }
  return Math.min(CARD_MAX_W, Math.max(CARD_MIN_W, Math.ceil(widest)))
})

// port row indices (0..rowCount-1)
const portRows  = computed(() => Array.from({ length: rowCount.value }, (_, i) => i))

// ── Handle positioning — aligned with port rows ────────────────────────────
function hStyle(index, _total) {
  const bodyStart = HEADER_H + summaryPx.value
  const posY      = bodyStart + index * PORT_H + PORT_H / 2
  const topPct    = (posY / cardH.value * 100).toFixed(1)
  const root = document.documentElement
  const s    = getComputedStyle(root)
  return {
    top:     topPct + '%',
    zIndex:  '100',
    width:   '12px',
    height:  '12px',
    background:   s.getPropertyValue('--handle-in-bg').trim()  || '#94a3b8',
    border:  '2px solid ' + (s.getPropertyValue('--handle-border').trim() || '#0f172a'),
    borderRadius: '50%',
    cursor:  'crosshair',
  }
}

// ── Delete ─────────────────────────────────────────────────────────────────
const { removeNodes } = useVueFlow()
const hovered = ref(false)
function remove() { removeNodes([props.id]) }
</script>

<style scoped>
.gn-root  { position: relative; }

.gn-card  {
  width: 130px; /* fallback until cardWidthPx's inline style applies */
  border: 1px solid var(--node-card-border);
  border-top: 3px solid #475569;
  border-radius: 8px;
  box-shadow: 0 4px 14px rgba(0,0,0,.3);
  overflow: visible;
  /* background: intentionally not set here — `.logic-node-surface` provides
     the opaque theme surface plus the inline `--node-tint` overlay. */
}

.gn-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 10px;
  border-radius: 5px 5px 0 0;
}
.gn-title {
  min-width: 0;
  overflow: hidden;
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .06em;
  color: var(--node-title-color);
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* A user-chosen name keeps its own casing — the uppercase treatment is for
   the generated type titles. */
.gn-title--custom { text-transform: none; letter-spacing: .02em; }
.gn-del   { flex-shrink:0; font-size:11px; color:var(--node-del-color); background:none; border:none; cursor:pointer; padding:0 2px; line-height:1; transition:color .15s; }
.gn-del:hover { color:#f87171; }

.gn-body  { padding: 0; }

.gn-summary {
  box-sizing: border-box;
  width: 100%;
  font-size: 10px;
  color: var(--node-summary-color);
  padding: 2px 10px;
  font-family: ui-monospace, monospace;
  border-bottom: 1px solid var(--node-card-border);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.gn-ports-rows { padding: 0 10px; }

.gn-port-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
/* cardWidthPx sizes the card to fit both labels of the widest row, but an
   extreme custom port/row label can still exceed the CARD_MAX_W cap —
   truncate gracefully instead of wrapping or overflowing the card. */
.gn-port-left  { font-size: 9px; color: var(--node-port-label); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.gn-port-right { font-size: 9px; color: var(--node-port-label); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: right; }

/* Inline negation toggle */
.gn-port-negate {
  font-size: 9px;
  color: var(--node-port-label);
  background: none;
  border: none;
  padding: 0 2px;
  cursor: pointer;
  border-radius: 3px;
  line-height: 1;
  transition: background .12s, color .12s;
}
/* Neutral grey rather than white/10 %: the card body is an opaque light or dark
   theme surface (#1074), and a white wash is invisible on the light one. */
.gn-port-negate:hover          { background: rgba(148,163,184,.28); color: var(--node-accent-hover); }
.gn-port-negate--active        { color: #f87171; font-weight: 700; }
.gn-port-negate--right         { margin-left: auto; }

.gn-debug {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  font-size: 9px;
  color: var(--node-debug-color);
  font-family: ui-monospace, monospace;
  padding: 2px 10px 4px;
  border-top: 1px solid var(--node-card-border);
  background: var(--node-debug-bg);
  border-radius: 0 0 6px 6px;
  letter-spacing: .02em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Handles */
.gn-root :deep(.vue-flow__handle) {
  background: var(--handle-in-bg) !important;
  border-color: var(--handle-border) !important;
}
.gn-root :deep(.vue-flow__handle.gn-out) {
  background: var(--handle-out-bg) !important;
}
.gn-root :deep(.vue-flow__handle:hover) {
  background: #38bdf8 !important;
  box-shadow: 0 0 0 4px rgba(56, 189, 248, 0.35) !important;
}
</style>
