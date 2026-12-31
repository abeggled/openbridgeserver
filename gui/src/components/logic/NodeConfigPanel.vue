<template>
  <div v-if="node" class="h-full flex flex-col bg-surface-800 border-l border-slate-200 dark:border-slate-700/60 relative flex-shrink-0" :style="{ width: panelWidth + 'px' }">
    <div
      class="absolute top-0 left-0 h-full w-1.5 -translate-x-1/2 cursor-ew-resize z-10 hover:bg-teal-500/40"
      :class="{ 'bg-teal-500/40': isResizingPanel }"
      @pointerdown="startPanelResize"
      :title="$t('logic.nodeConfig.resizeHandle')"
    />

    <!-- Header — the user-defined block name is the heading and stays editable
         here (and therefore in the debug values tab, issue #1157); the block
         type and the generated node id follow as secondary information. -->
    <div class="px-4 py-3 border-b border-slate-200 dark:border-slate-700/60 flex items-start justify-between gap-2">
      <div class="min-w-0 flex-1">
        <input
          v-model="localData.label"
          type="text"
          maxlength="80"
          class="w-full bg-transparent border-0 border-b border-transparent hover:border-slate-300 dark:hover:border-slate-600 focus:border-teal-500 focus:outline-none px-0 py-0.5 text-sm font-semibold text-slate-700 dark:text-slate-200 placeholder:font-normal placeholder:text-slate-400"
          :placeholder="defaultNodeTitle"
          :aria-label="$t('logic.blockName.label')"
          :title="$t('logic.blockName.panelHint')"
          data-testid="node-label-input"
          @change="onNodeLabelChange"
          @keydown.enter.prevent="onNodeLabelChange"
        />
        <p class="mt-0.5 text-[10px] text-slate-500 truncate" :title="node.id" data-testid="node-identity">
          {{ $t('logic.blockName.typeAndId', { type: defaultNodeTitle, id: node.id }) }}
        </p>
      </div>
      <div class="flex items-center gap-1 shrink-0">
        <button @click="$emit('close')" class="btn-icon text-slate-500">
          <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/>
          </svg>
        </button>
        <!-- The block's own help, the same as its palette entry (#1411);
             the general block-config page only for blocks without one -->
        <HelpButton :help-id="nodeDef?.help_id || 'logic-node-config'" />
      </div>
    </div>

    <!-- ── Tab bar — the block's own setting tabs plus, while debug mode is
             active, the debug values of that block (issue #1128) ────────── -->
    <div v-if="panelTabs.length > 1" class="flex border-b border-slate-200 dark:border-slate-700/60" data-testid="node-panel-tabs">
      <button v-for="tab in panelTabs" :key="tab.id"
        :data-testid="'node-panel-tab-' + tab.id"
        @click="selectPanelTab(tab)"
        :title="tab.label"
        :class="['tab-btn', isPanelTabActive(tab) && 'tab-btn--active', tab.debug && 'tab-btn--debug']">
        <span class="tab-btn__label">{{ tab.label }}</span>
        <span v-if="tab.dot" class="tab-dot">•</span>
      </button>
    </div>

    <!-- Block settings — hidden while the debug tab is shown. Wrapped in a
         render-only template element so the existing per-type layout keeps its
         own flex child of the panel root; edits in progress live in script
         state and are unaffected by the switch. -->
    <template v-if="!debugMode || panelTab === 'settings'">

    <!-- ── DataPoint nodes: one pane per setting tab of the bar above ─── -->
    <template v-if="isDatapointNode">

      <div class="flex-1 overflow-y-auto">

        <!-- Verbindung -->
        <div v-show="activeTab === 'connection'" class="p-4 flex flex-col h-full">
          <p class="text-xs text-slate-500 mb-3 shrink-0">{{ nodeDescription(nodeDef) }}</p>
          <div class="flex flex-col flex-1 min-h-0 gap-1">
            <label class="label shrink-0">{{ $t('logic.ports.object') }}</label>
            <input v-model="dpSearch" type="text" class="input text-sm shrink-0" :placeholder="$t('logic.nodeConfig.connection.searchPlaceholder')" data-testid="dp-search" @input="searchDps" />
            <div v-if="dpResults.length"
              class="mt-1 bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg overflow-hidden flex-1 min-h-0 overflow-y-auto">
              <button v-for="dp in dpResults" :key="dp.id"
                @click="selectDp(dp)"
                class="w-full text-left px-3 py-1.5 text-xs hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200">
                {{ dp.name }}
                <span class="text-slate-500 ml-1">{{ dp.data_type }}</span>
              </button>
            </div>
            <div v-if="localData.datapoint_name" class="mt-1 text-xs text-teal-400 shrink-0">
              ✓ {{ localData.datapoint_name }}
            </div>
          </div>
        </div>

        <!-- Transformation -->
        <div v-show="activeTab === 'transform'" class="p-4 flex flex-col gap-3">
          <div class="section-label">{{ $t('logic.nodeConfig.transform.sectionLabel') }}</div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.transform.formulaLabel') }} <span class="text-slate-500 font-normal">{{ $t('logic.nodeConfig.transform.formulaVar', { var: 'x' }) }} <code class="text-teal-400">x</code></span></label>
            <div class="flex gap-2">
              <select v-model="formulaPreset" @change="onPresetChange" class="input text-xs flex-1 min-w-0">
                <option value="">{{ $t('logic.nodeConfig.transform.presetPlaceholder') }}</option>
                <optgroup :label="$t('logic.nodeConfig.transform.multiplyGroup')">
                  <option v-for="p in MULTIPLY_PRESETS" :key="p.f" :value="p.f">{{ p.label }}</option>
                </optgroup>
                <optgroup :label="$t('logic.nodeConfig.transform.divideGroup')">
                  <option v-for="p in DIVIDE_PRESETS" :key="p.f" :value="p.f">{{ p.label }}</option>
                </optgroup>
                <optgroup :label="$t('logic.nodeConfig.transform.customGroup')">
                  <option value="__custom__">{{ $t('logic.nodeConfig.transform.customFormula') }}</option>
                </optgroup>
              </select>
              <input
                v-model="localData.value_formula"
                @input="onFormulaInput"
                @change="emitUpdate"
                class="input text-xs font-mono w-28 shrink-0"
                placeholder="x * 100" />
            </div>
            <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.transform.formulaHint') }}</p>
          </div>

          <div class="section-label mt-1">{{ $t('logic.nodeConfig.transform.mapSection') }}</div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.transform.mapSection') }} <span class="text-slate-500 font-normal text-xs">{{ $t('logic.nodeConfig.common.optional') }}</span></label>
            <select v-model="valueMapPreset" @change="onValueMapPresetChange" class="input text-xs"
              data-testid="value-map-preset">
              <option v-for="p in VALUE_MAP_PRESETS" :key="p.key" :value="p.key">{{ p.label }}</option>
            </select>
            <div v-if="valueMapPreset === 'custom'" class="mt-1">
              <textarea
                v-model="valueMapCustom"
                @input="onValueMapCustomInput"
                @change="onValueMapCustomChange"
                class="input text-xs font-mono h-24 resize-y"
                :placeholder="$t('logic.nodeConfig.transform.valuemapPlaceholder')"
                data-testid="value-map-custom"
              />
              <p v-if="valueMapCustomError" class="text-xs text-red-400 mt-0.5">{{ valueMapCustomError }}</p>
              <p class="text-xs text-slate-500 mt-0.5">{{ $t('logic.nodeConfig.transform.mapJsonHint') }}</p>
            </div>
            <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.transform.mapAfterFormula') }}</p>
          </div>
        </div>

        <!-- Filter -->
        <div v-show="activeTab === 'filter'" class="p-4 flex flex-col gap-4">

          <div>
            <div class="section-label">{{ $t('logic.nodeConfig.filter.timeSection') }}</div>
            <label class="label mt-2">{{ $t('logic.nodeConfig.filter.minInterval', { action: $t(isWrite ? 'logic.nodeConfig.filter.writes' : 'logic.nodeConfig.filter.triggers') }) }}</label>
            <div class="flex gap-2 mt-1">
              <input
                v-model="localData.throttle_value"
                @change="emitUpdate"
                type="number" min="0"
                class="input text-sm flex-1"
                :placeholder="$t('logic.nodeConfig.filter.throttlePlaceholder')" />
              <select v-model="localData.throttle_unit" @change="emitUpdate" class="input text-sm w-20 shrink-0">
                <option value="ms">ms</option>
                <option value="s">s</option>
                <option value="min">min</option>
                <option value="h">h</option>
              </select>
            </div>
            <p class="text-xs text-slate-500 mt-1">
              {{ $t('logic.nodeConfig.filter.throttleHint', { action: $t(isWrite ? 'logic.nodeConfig.filter.writes' : 'logic.nodeConfig.filter.triggers') }) }}
            </p>
          </div>

          <div>
            <div class="section-label">{{ $t('logic.nodeConfig.filter.valueSection') }}</div>

            <label class="flex items-start gap-2 mt-2 cursor-pointer">
              <input
                type="checkbox"
                :checked="boolVal(isWrite ? 'only_on_change' : 'trigger_on_change')"
                @change="e => { setBool(isWrite ? 'only_on_change' : 'trigger_on_change', e.target.checked); emitUpdate() }"
                class="mt-0.5 accent-teal-500" />
              <span class="text-xs text-slate-600 dark:text-slate-300 leading-snug">
                {{ isWrite
                  ? $t('logic.nodeConfig.filter.onlyOnChangeWrite')
                  : $t('logic.nodeConfig.filter.onlyOnChangeTrigger') }}
              </span>
            </label>

            <label class="label mt-3">{{ $t('logic.nodeConfig.filter.minDelta', { action: $t(isWrite ? 'logic.nodeConfig.filter.write' : 'logic.nodeConfig.filter.trigger') }) }}</label>
            <div class="flex gap-2 mt-1">
              <div class="flex-1">
                <input
                  v-model="localData.min_delta"
                  @change="emitUpdate"
                  type="number" min="0" step="any"
                  class="input text-sm w-full"
                  :placeholder="$t('logic.nodeConfig.filter.deltaPlaceholder')" />
                <p class="text-xs text-slate-600 mt-0.5">{{ $t('logic.nodeConfig.filter.absolute') }}</p>
              </div>
              <div v-if="!isWrite" class="flex-1">
                <input
                  v-model="localData.min_delta_pct"
                  @change="emitUpdate"
                  type="number" min="0" step="any"
                  class="input text-sm w-full"
                  :placeholder="$t('logic.nodeConfig.filter.relativePlaceholder')" />
                <p class="text-xs text-slate-600 mt-0.5">{{ $t('logic.nodeConfig.filter.relative') }}</p>
              </div>
            </div>
            <p class="text-xs text-slate-500 mt-1">
              {{ $t('logic.nodeConfig.filter.deltaHint') }}
            </p>
          </div>
        </div>

      </div>
    </template>

    <!-- ── Trigger node: cron builder ──────────────────────────────────── -->
    <template v-else-if="isCronNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- Presets -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.cron.presetsLabel') }}</label>
          <select :value="cronPresetValue" @change="onCronPresetChange" class="input text-sm">
            <option value="">{{ $t('logic.nodeConfig.cron.presetPlaceholder') }}</option>
            <optgroup :label="$t('logic.nodeConfig.cron.intervalGroup')">
              <option v-for="p in CRON_PRESETS_INTERVAL" :key="p.expr" :value="p.expr">{{ p.label }}</option>
            </optgroup>
            <optgroup :label="$t('logic.nodeConfig.cron.hourlyGroup')">
              <option v-for="p in CRON_PRESETS_HOURLY" :key="p.expr" :value="p.expr">{{ p.label }}</option>
            </optgroup>
            <optgroup :label="$t('logic.nodeConfig.cron.dailyGroup')">
              <option v-for="p in CRON_PRESETS_DAILY" :key="p.expr" :value="p.expr">{{ p.label }}</option>
            </optgroup>
            <optgroup :label="$t('logic.nodeConfig.cron.otherGroup')">
              <option v-for="p in CRON_PRESETS_OTHER" :key="p.expr" :value="p.expr">{{ p.label }}</option>
            </optgroup>
          </select>
          <p v-if="cronDescription" class="text-xs text-amber-400 mt-1">▶ {{ cronDescription }}</p>
        </div>

        <!-- Visual field builder -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.cron.customizeLabel') }}</label>
          <div class="cron-grid mt-1">
            <div v-for="f in CRON_FIELD_LABELS" :key="f.key" class="cron-field">
              <input
                v-model="cronFields.find(cf => cf.key === f.key).value"
                @input="onCronFieldChange"
                class="input text-sm text-center font-mono px-1"
                :placeholder="f.placeholder"
                :title="f.label + ' (' + f.hint + ')'"
              />
              <span class="cron-field-label">{{ f.label }}</span>
              <span class="cron-field-hint">{{ f.hint }}</span>
            </div>
          </div>
          <div class="cron-legend mt-2">
            <span><code>*</code> {{ $t('logic.nodeConfig.cron.legendEvery') }}</span>
            <span><code>*/5</code> {{ $t('logic.nodeConfig.cron.legendEveryN') }}</span>
            <span><code>1-5</code> {{ $t('logic.nodeConfig.cron.legendRange') }}</span>
            <span><code>1,3</code> {{ $t('logic.nodeConfig.cron.legendList') }}</span>
            <span><code>22-2</code> {{ $t('logic.nodeConfig.cron.legendWrap') }}</span>
          </div>
          <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.cron.secondsHint') }}</p>
        </div>

        <!-- Raw expression -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.cron.exprLabel') }}</label>
          <input
            v-model="localData.cron"
            @change="onCronExprChange"
            class="input text-sm font-mono"
            placeholder="0 7 * * *"
          />
          <p class="text-xs text-slate-500 mt-1">
            {{ $t('logic.nodeConfig.cron.exprHint') }}
            — <a href="https://crontab.guru" target="_blank" rel="noopener"
               class="text-amber-400 hover:underline">crontab.guru ↗</a>
          </p>
          <p v-if="cronRejected" class="text-xs text-amber-500 mt-1" data-testid="cron-rejected">
            {{ $t('logic.nodeConfig.cron.rejected') }}
          </p>
          <p v-else-if="cronCheck && !cronCheck.valid" class="text-xs text-red-500 mt-1" data-testid="cron-error">
            {{ cronErrorText }}
          </p>
          <div v-else-if="cronCheck && cronCheck.valid" class="text-xs text-slate-500 mt-1" data-testid="cron-next-runs">
            {{ $t('logic.nodeConfig.cron.nextRuns') }}
            <ul class="font-mono mt-0.5">
              <li v-for="run in cronCheck.next_runs" :key="run">{{ cronRunText(run, cronCheck.next_runs) }}</li>
            </ul>
          </div>
        </div>
      </div>
    </template>

    <!-- ── math_formula: Formel + Ausgangs-Transformation ──────────────── -->
    <template v-else-if="isMathFormulaNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- Hauptformel -->
        <div class="form-group">
          <div class="section-label">{{ $t('logic.nodeConfig.mathFormula.mainSection') }}</div>
          <label class="label">{{ $t('logic.nodeConfig.transform.formulaLabel') }} <span class="text-slate-500 font-normal">{{ $t('logic.nodeConfig.mathFormula.varsHint') }} <code class="text-teal-400">a</code>, <code class="text-teal-400">b</code></span></label>
          <input
            v-model="localData.formula"
            @change="emitUpdate"
            class="input text-sm font-mono"
            placeholder="a + b" />
          <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.transform.formulaHint') }}</p>
        </div>

        <!-- Ausgangs-Transformation -->
        <div class="form-group">
          <div class="section-label">{{ $t('logic.nodeConfig.mathFormula.outputSection') }}</div>
          <label class="label">{{ $t('logic.nodeConfig.transform.formulaLabel') }} <span class="text-slate-500 font-normal">{{ $t('logic.nodeConfig.mathFormula.outputVarHint') }} <code class="text-teal-400">x</code></span></label>
          <div class="flex gap-2">
            <select :value="outputFormulaPreset" @change="onOutputPresetChange" class="input text-xs flex-1 min-w-0">
              <option value="">{{ $t('logic.nodeConfig.transform.presetPlaceholder') }}</option>
              <optgroup :label="$t('logic.nodeConfig.transform.multiplyGroup')">
                <option v-for="p in MULTIPLY_PRESETS" :key="p.f" :value="p.f">{{ p.label }}</option>
              </optgroup>
              <optgroup :label="$t('logic.nodeConfig.transform.divideGroup')">
                <option v-for="p in DIVIDE_PRESETS" :key="p.f" :value="p.f">{{ p.label }}</option>
              </optgroup>
              <optgroup :label="$t('logic.nodeConfig.transform.customGroup')">
                <option value="__custom__">{{ $t('logic.nodeConfig.transform.customFormula') }}</option>
              </optgroup>
            </select>
            <input
              v-model="localData.output_formula"
              @change="emitUpdate"
              class="input text-xs font-mono w-28 shrink-0"
              placeholder="x * 100" />
          </div>
          <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.mathFormula.noTransform') }}</p>
        </div>
      </div>
    </template>

    <!-- ── math_rules: input count + ordered calculation rules ──────────── -->
    <template v-else-if="isMathRulesNode">
      <MathRulesConfig :key="node.id" :data="localData" :description="nodeDescription(nodeDef)" @update="onBlockEditorUpdate" />
    </template>

    <!-- ── value_sequence: GUI-first step editor ─────────────────────── -->
    <template v-else-if="isValueSequenceNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.value_sequence.run_mode') }}</label>
          <select v-model="localData.run_mode" class="input text-sm" @change="emitUpdate">
            <option value="once">{{ $t('logic.nodeConfig.value_sequence.modes.once') }}</option>
            <option value="repeat_count">{{ $t('logic.nodeConfig.value_sequence.modes.repeat_count') }}</option>
            <option value="while_condition">{{ $t('logic.nodeConfig.value_sequence.modes.while_condition') }}</option>
          </select>
        </div>
        <div v-if="localData.run_mode === 'repeat_count'" class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.value_sequence.repeat_count') }}</label>
          <input v-model.number="localData.repeat_count" type="number" min="1" class="input text-sm" @change="emitUpdate" />
        </div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.value_sequence.restart_policy') }}</label>
          <select v-model="localData.restart_policy" class="input text-sm" @change="emitUpdate">
            <option value="ignore">{{ $t('logic.nodeConfig.value_sequence.policies.ignore') }}</option>
            <option value="restart">{{ $t('logic.nodeConfig.value_sequence.policies.restart') }}</option>
            <option value="queue">{{ $t('logic.nodeConfig.value_sequence.policies.queue') }}</option>
          </select>
        </div>
        <label class="flex gap-2 text-xs text-slate-600 dark:text-slate-300"><input v-model="localData.cancel_when_condition_false" type="checkbox" @change="emitUpdate" />{{ $t('logic.nodeConfig.value_sequence.cancel_when_condition_false') }}</label>
        <div class="flex gap-2">
          <button type="button" class="btn-secondary btn-sm" data-testid="sequence-add" @click="addSequenceStep">{{ $t('logic.nodeConfig.value_sequence.add') }}</button>
          <button type="button" class="btn-secondary btn-sm" data-testid="sequence-blink" @click="applySequencePreset">{{ $t('logic.nodeConfig.value_sequence.blink') }}</button>
        </div>
        <div v-for="(step, index) in sequenceSteps" :key="index" class="border border-slate-700 rounded-lg p-3 flex flex-col gap-2" :data-testid="`sequence-step-${index}`">
          <div class="flex justify-between items-center"><span class="text-xs font-semibold text-amber-400">{{ $t('logic.nodeConfig.value_sequence.step', { n: index + 1 }) }}</span><div class="flex gap-2"><button class="text-xs" @click="moveSequenceStep(index, -1)">↑</button><button class="text-xs" @click="moveSequenceStep(index, 1)">↓</button><button class="text-xs text-teal-400" @click="duplicateSequenceStep(index)">{{ $t('logic.nodeConfig.value_sequence.duplicate') }}</button><button class="text-xs text-red-400" @click="removeSequenceStep(index)">×</button></div></div>
          <input v-model="sequenceSearches[index]" class="input text-xs" :placeholder="$t('logic.nodeConfig.value_sequence.object')" @input="onSequenceSearchInput(index)" />
          <div v-if="sequenceDpResults[index]?.length" class="max-h-24 overflow-y-auto border border-slate-700 rounded">
            <button v-for="dp in sequenceDpResults[index]" :key="dp.id" class="block w-full text-left px-2 py-1 text-xs hover:bg-slate-700" @click="selectSequenceDp(index, dp)">{{ dp.name }} <span class="text-slate-500">{{ dp.data_type }}</span></button>
          </div>
          <input v-model="step.value" class="input text-xs" :placeholder="$t('logic.nodeConfig.value_sequence.value')" @change="saveSequenceSteps" />
          <div class="flex gap-2"><input v-model.number="step.delay_ms" type="number" min="0" class="input text-xs" @change="saveSequenceSteps" /><span class="text-xs self-center">ms</span></div>
        </div>
      </div>
    </template>

    <!-- ── api_client: special rendering with conditional auth fields ──── -->
    <template v-else-if="isApiClientNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- Standard request fields -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.urlLabel') }}</label>
          <div class="flex gap-2">
            <input v-model="localData.url" type="text" class="input text-sm flex-1 min-w-0" @change="emitUpdate"
              data-testid="api-client-url" />
            <button type="button" class="btn-secondary btn-sm shrink-0" :disabled="urlTargetChecking || !localData.url" @click="checkApiClientUrlTarget" data-testid="api-client-check-target">
              {{ $t('logic.nodeConfig.apiClient.checkTarget') }}
            </button>
          </div>
          <VariablePathHelper
            :path="localData.url || ''"
            :obs-slots="blockObsSlots"
            @insert="appendVariable('url', $event)"
          />
          <div v-if="urlTargetDecision" :class="['mt-2 p-3 rounded-lg border text-xs', urlTargetDecision.allowed ? 'bg-green-500/10 border-green-500/30 text-green-700 dark:text-green-300' : 'bg-amber-500/10 border-amber-500/30 text-amber-700 dark:text-amber-300']">
            <div class="font-semibold">{{ urlTargetDecision.allowed ? $t('logic.nodeConfig.apiClient.targetAllowed') : $t('logic.nodeConfig.apiClient.targetBlocked') }}</div>
            <p class="mt-1">{{ urlTargetDecision.reason }}</p>
            <p v-if="urlTargetDecision.resolved_ips?.length" class="mt-1 font-mono break-all">{{ urlTargetDecision.resolved_ips.join(', ') }}</p>
            <button v-if="auth.isAdmin && !urlTargetDecision.allowed && urlTargetDecision.suggested_target" type="button" class="btn-primary btn-sm mt-2" :disabled="urlTargetSaving" @click="allowApiClientTarget" data-testid="api-client-allow-target">
              {{ $t('logic.nodeConfig.apiClient.allowTarget', { target: urlTargetDecision.suggested_target }) }}
            </button>
          </div>
          <div v-if="urlTargetMsg" :class="['mt-2 p-2 rounded text-xs', urlTargetMsg.ok ? 'bg-green-500/10 text-green-500' : 'bg-red-500/10 text-red-500']">{{ urlTargetMsg.text }}</div>
        </div>
        <ObjectVariablesEditor
          :key="node?.id"
          v-model="localData.variables"
          test-id-prefix="api-client"
          :hint="$t('logic.nodeConfig.apiClient.variablesHint')"
          @update:model-value="emitUpdate"
        />
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.methodLabel') }}</label>
          <select v-model="localData.method" class="input text-sm" @change="emitUpdate"
            data-testid="api-client-method">
            <option v-for="m in ['GET','POST','PUT','PATCH','DELETE']" :key="m" :value="m">{{ m }}</option>
          </select>
        </div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.requestContentType') }}</label>
          <select v-model="localData.content_type" class="input text-sm" @change="emitUpdate">
            <option v-for="ct in ['application/json','text/plain','application/x-www-form-urlencoded']" :key="ct" :value="ct">{{ ct }}</option>
          </select>
        </div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.responseContentType') }}</label>
          <select v-model="localData.response_type" class="input text-sm" @change="emitUpdate"
            data-testid="api-client-response-type">
            <option value="application/json">application/json</option>
            <option value="text/plain">text/plain</option>
          </select>
        </div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.headersLabel') }}</label>
          <input v-model="localData.headers" type="text" class="input text-sm font-mono" @change="emitUpdate"
            :placeholder="$t('logic.nodeConfig.apiClient.headersPlaceholder')" />
          <VariablePathHelper :path="localData.headers || ''" :obs-slots="blockObsSlots" @insert="appendVariable('headers', $event)" />
        </div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.timeoutLabel') }}</label>
          <input
            v-model="localData.timeout_s"
            type="number"
            min="1"
            step="any"
            class="input text-sm"
            data-testid="api-client-timeout"
            @change="emitBoundedUpdate('timeout_s', { type: 'number', min: 1 })"
          />
        </div>
        <label class="flex items-center gap-2 cursor-pointer">
          <input type="checkbox" v-model="localData.verify_ssl" @change="emitUpdate" class="accent-teal-500" />
          <span class="text-xs text-slate-600 dark:text-slate-300">{{ $t('logic.nodeConfig.apiClient.verifySsl') }}</span>
        </label>

        <!-- Auth section -->
        <div class="section-label mt-1">{{ $t('logic.nodeConfig.apiClient.authSection') }}</div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.apiClient.authType') }}</label>
          <select v-model="localData.auth_type" class="input text-sm" @change="emitUpdate"
            data-testid="api-client-auth-type">
            <option value="none">{{ $t('logic.nodeConfig.apiClient.authNone') }}</option>
            <option value="basic">{{ $t('logic.nodeConfig.apiClient.authBasic') }}</option>
            <option value="digest">{{ $t('logic.nodeConfig.apiClient.authDigest') }}</option>
            <option value="bearer">{{ $t('logic.nodeConfig.apiClient.authBearer') }}</option>
          </select>
        </div>
        <template v-if="localData.auth_type === 'basic' || localData.auth_type === 'digest'">
          <div class="form-group" data-testid="api-client-auth-basic">
            <label class="label">{{ $t('logic.nodeConfig.apiClient.username') }}</label>
            <input v-model="localData.auth_username" type="text" class="input text-sm"
              autocomplete="off" @change="emitUpdate" />
            <VariablePathHelper :path="localData.auth_username || ''" :obs-slots="blockObsSlots" @insert="appendVariable('auth_username', $event)" />
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.apiClient.password') }}</label>
            <input v-model="localData.auth_password" type="password" class="input text-sm"
              autocomplete="new-password" @change="emitUpdate" />
            <VariablePathHelper :path="localData.auth_password || ''" :obs-slots="blockObsSlots" @insert="appendVariable('auth_password', $event)" />
          </div>
        </template>
        <template v-if="localData.auth_type === 'bearer'">
          <div class="form-group" data-testid="api-client-auth-bearer">
            <label class="label">{{ $t('logic.nodeConfig.apiClient.authBearer') }}</label>
            <input v-model="localData.auth_token" type="password" class="input text-sm"
              autocomplete="new-password" @change="emitUpdate" />
            <VariablePathHelper :path="localData.auth_token || ''" :obs-slots="blockObsSlots" @insert="appendVariable('auth_token', $event)" />
          </div>
        </template>
      </div>
    </template>

    <!-- ── string_concat ────────────────────────────────────────────────── -->
    <template v-else-if="isStringConcatNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- Count + Separator -->
        <div class="flex gap-3">
          <div class="form-group flex-1">
            <label class="label">{{ $t('logic.nodeConfig.stringConcat.inputCount') }}</label>
            <input
              type="number" min="2" max="20"
              :value="concatCount"
              @change="onConcatCountChange"
              class="input text-sm"
              data-testid="concat-count"
            />
          </div>
          <div class="form-group flex-1">
            <label class="label">{{ $t('logic.nodeConfig.stringConcat.separator') }}</label>
            <input
              v-model="localData.separator"
              @change="emitUpdate"
              class="input text-sm font-mono"
              :placeholder="$t('logic.nodeConfig.stringConcat.separatorPlaceholder')"
              data-testid="concat-separator"
            />
          </div>
        </div>

        <!-- Per-slot static text -->
        <div class="section-label">{{ $t('logic.nodeConfig.stringConcat.staticSection') }}</div>
        <p class="text-xs text-slate-500 -mt-2">{{ $t('logic.nodeConfig.stringConcat.staticHint') }}</p>
        <div class="flex flex-col gap-2">
          <div v-for="i in concatSlots" :key="i" class="flex flex-col gap-1">
            <div class="flex items-center gap-2">
              <span class="text-xs text-slate-400 w-5 text-right shrink-0">{{ i }}</span>
              <input
                :value="localData[`text_${i}`] ?? ''"
                @input="localData[`text_${i}`] = $event.target.value"
                @change="emitUpdate"
                class="input text-sm flex-1"
                :placeholder="$t('logic.nodeConfig.stringConcat.inputPlaceholder', { n: i })"
                :data-testid="`concat-text-${i}`"
              />
            </div>
            <VariablePathHelper :path="localData[`text_${i}`] || ''" :obs-slots="blockObsSlots" @insert="appendVariable(`text_${i}`, $event)" />
          </div>
        </div>
        <ObjectVariablesEditor :key="node?.id" v-model="localData.variables" test-id-prefix="concat" :hint="$t('logic.variables.textHint')" @update:model-value="emitUpdate" />
        <IssueList :issues="blockIssues" />
      </div>
    </template>

    <!-- ── string_replace: ordered search/replace rules (issue #871) ────── -->
    <template v-else-if="isStringReplaceNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <div class="flex items-center justify-between">
          <span class="section-label">{{ $t('logic.nodeConfig.stringReplace.rules') }}</span>
          <button
            @click="addReplaceRule()"
            class="btn-secondary btn-sm text-teal-400"
            data-testid="replace-rule-add"
          >{{ $t('logic.nodeConfig.rules.add') }}</button>
        </div>
        <p class="text-xs text-slate-500 -mt-2">{{ $t('logic.nodeConfig.stringReplace.orderHint') }}</p>

        <div
          v-for="(rule, i) in stringReplaceRules" :key="i"
          class="rule-row"
          :data-testid="`replace-rule-${i}`"
        >
          <div class="flex items-center gap-2">
            <span class="text-xs font-mono text-slate-400 w-5 shrink-0">{{ i + 1 }}</span>
            <select
              :value="replaceRuleIsRegex(rule) ? 'regex' : 'plain'"
              @change="updateReplaceRule(i, 'mode', $event.target.value)"
              class="input text-xs flex-1"
              :data-testid="`replace-rule-mode-${i}`"
            >
              <option value="plain">{{ $t('logic.nodeConfig.stringReplace.modes.plain') }}</option>
              <option value="regex">{{ $t('logic.nodeConfig.stringReplace.modes.regex') }}</option>
            </select>
            <button
              @click="moveReplaceRule(i, -1)"
              class="text-xs text-slate-500 hover:text-slate-300 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
              :disabled="i === 0"
              :title="$t('logic.nodeConfig.stringReplace.moveUp')"
              :data-testid="`replace-rule-up-${i}`"
            >↑</button>
            <button
              @click="moveReplaceRule(i, 1)"
              class="text-xs text-slate-500 hover:text-slate-300 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
              :disabled="i === stringReplaceRules.length - 1"
              :title="$t('logic.nodeConfig.stringReplace.moveDown')"
              :data-testid="`replace-rule-down-${i}`"
            >↓</button>
            <button
              @click="removeReplaceRule(i)"
              class="text-xs text-red-400 hover:text-red-300 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
              :disabled="stringReplaceRules.length <= 1"
              :title="$t('logic.nodeConfig.rules.remove')"
              :data-testid="`replace-rule-remove-${i}`"
            >×</button>
          </div>

          <div class="form-group">
            <label class="label">{{ replaceRuleIsRegex(rule) ? $t('logic.nodeConfig.stringReplace.patternLabel') : $t('logic.nodeConfig.stringReplace.searchLabel') }}</label>
            <input
              :value="rule.search ?? ''"
              @input="updateReplaceRule(i, 'search', $event.target.value)"
              class="input text-xs font-mono"
              :placeholder="replaceRuleIsRegex(rule) ? $t('logic.nodeConfig.stringReplace.patternPlaceholder') : $t('logic.nodeConfig.stringReplace.searchPlaceholder')"
              :data-testid="`replace-rule-search-${i}`"
            />
          </div>

          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.stringReplace.replaceLabel') }}</label>
            <input
              :value="rule.replace ?? ''"
              @input="updateReplaceRule(i, 'replace', $event.target.value)"
              class="input text-xs font-mono"
              :placeholder="$t('logic.nodeConfig.stringReplace.replacePlaceholder')"
              :data-testid="`replace-rule-replacement-${i}`"
            />
            <VariablePathHelper :path="rule.replace || ''" :obs-slots="blockObsSlots" @insert="updateReplaceRule(i, 'replace', `${rule.replace || ''}${$event}`)" />
            <p v-if="replaceRuleIsRegex(rule)" class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.stringReplace.groupHint') }}</p>
          </div>

          <label class="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              :checked="replaceRuleFlag(rule, 'case_sensitive')"
              @change="updateReplaceRule(i, 'case_sensitive', $event.target.checked)"
              class="accent-teal-500"
              :data-testid="`replace-rule-case-${i}`"
            />
            <span class="text-xs text-slate-600 dark:text-slate-300">{{ $t('logic.nodeConfig.rules.caseSensitive') }}</span>
          </label>

          <label class="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              :checked="replaceRuleFlag(rule, 'replace_all')"
              @change="updateReplaceRule(i, 'replace_all', $event.target.checked)"
              class="accent-teal-500"
              :data-testid="`replace-rule-all-${i}`"
            />
            <span class="text-xs text-slate-600 dark:text-slate-300">{{ $t('logic.nodeConfig.stringReplace.replaceAll') }}</span>
          </label>
        </div>
        <ObjectVariablesEditor :key="node?.id" v-model="localData.variables" test-id-prefix="replace" :hint="$t('logic.variables.replaceHint')" @update:model-value="emitUpdate" />
        <IssueList :issues="blockIssues" />
      </div>
    </template>

    <!-- ── sensor_watchdog: per-input timeout/fault-value rows ──────────── -->
    <template v-else-if="isSensorWatchdogNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <div class="flex items-center justify-between">
          <span class="section-label">{{ $t('logic.nodeConfig.sensorWatchdog.inputs') }}</span>
          <button
            @click="addWatchdogInput()"
            class="btn-secondary btn-sm text-teal-400 disabled:opacity-40 disabled:cursor-not-allowed"
            :disabled="watchdogInputs.length >= 10"
            data-testid="watchdog-input-add"
          >{{ $t('logic.nodeConfig.sensorWatchdog.add') }}</button>
        </div>

        <div
          v-for="(entry, i) in watchdogInputs" :key="i"
          class="rule-row"
          :data-testid="`watchdog-input-${i}`"
        >
          <div class="flex items-center gap-2">
            <span class="text-xs font-mono text-slate-400 w-5 shrink-0">{{ i + 1 }}</span>
            <input
              :value="entry.label"
              @input="updateWatchdogInput(i, 'label', $event.target.value)"
              class="input text-xs flex-1"
              :placeholder="$t('logic.nodeConfig.sensorWatchdog.labelPlaceholder')"
              :data-testid="`watchdog-input-label-${i}`"
            />
            <button
              @click="removeWatchdogInput(i)"
              class="text-xs text-red-400 hover:text-red-300 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
              :disabled="watchdogInputs.length <= 1"
              :title="$t('logic.nodeConfig.sensorWatchdog.remove')"
              :data-testid="`watchdog-input-remove-${i}`"
            >{{ $t('logic.nodeConfig.sensorWatchdog.removeShort') }}</button>
          </div>

          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.sensorWatchdog.timeoutLabel') }}</label>
            <input
              type="number" min="1" step="any"
              :value="entry.timeout_s ?? 60"
              @input="updateWatchdogInput(i, 'timeout_s', $event.target.value)"
              class="input text-xs"
              :data-testid="`watchdog-input-timeout-${i}`"
            />
          </div>

          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.sensorWatchdog.faultValueLabel') }}</label>
            <input
              :value="entry.fault_value ?? ''"
              @input="updateWatchdogInput(i, 'fault_value', $event.target.value)"
              class="input text-xs"
              :placeholder="$t('logic.nodeConfig.sensorWatchdog.faultValuePlaceholder')"
              :data-testid="`watchdog-input-fault-value-${i}`"
            />
          </div>

          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.sensorWatchdog.repeatLabel') }}</label>
            <input
              type="number" min="0" step="any"
              :value="entry.repeat_s ?? 0"
              @input="updateWatchdogInput(i, 'repeat_s', $event.target.value)"
              class="input text-xs"
              :placeholder="$t('logic.nodeConfig.sensorWatchdog.repeatPlaceholder')"
              :data-testid="`watchdog-input-repeat-${i}`"
            />
            <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.sensorWatchdog.repeatHint') }}</p>
          </div>
        </div>
      </div>
    </template>

    <!-- ── hems_surplus: grid measurement + priority-ordered consumer list ── -->
    <template v-else-if="isHemsSurplusNode">
      <HemsSurplusConfig :data="localData" :description="nodeDescription(nodeDef)" :outputs="debugOutputs" @update="onBlockEditorUpdate" />
    </template>

    <!-- ── decision / value_mapping ─────────────────────────────────────── -->
    <template v-else-if="isDecisionNode || isValueMappingNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <template v-if="isValueMappingNode">
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.mapping.outputType') }}</label>
            <select v-model="localData.output_type" class="input text-sm" @change="emitUpdate" data-testid="mapping-output-type">
              <option value="bool">BOOL</option>
              <option value="int">INT</option>
              <option value="float">FLOAT</option>
              <option value="string">STRING</option>
            </select>
          </div>
        </template>

        <div class="flex items-center justify-between">
          <span class="section-label">{{ isDecisionNode ? $t('logic.nodeConfig.decision.conditions') : $t('logic.nodeConfig.mapping.rules') }}</span>
          <button
            @click="isDecisionNode ? addDecisionCondition() : addMappingRule()"
            class="btn-secondary btn-sm text-teal-400"
            data-testid="rule-add"
          >{{ $t('logic.nodeConfig.rules.add') }}</button>
        </div>

        <div
          v-for="(rule, i) in conditionRows" :key="rule.handle || i"
          class="rule-row"
          :data-testid="`rule-row-${i}`"
        >
          <div class="flex items-center gap-2">
            <span class="text-xs font-mono text-slate-400 w-5 shrink-0">{{ i + 1 }}</span>
            <input
              :value="conditionRowName(rule, i)"
              @input="updateConditionRow(i, 'name', $event.target.value)"
              class="input text-xs flex-1"
              :placeholder="$t('logic.nodeConfig.rules.namePlaceholder')"
            />
            <button
              @click="removeConditionRow(i)"
              class="text-xs text-red-400 hover:text-red-300 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
              :disabled="conditionRows.length <= 2"
              :title="$t('logic.nodeConfig.rules.remove')"
            >{{ $t('logic.nodeConfig.rules.removeShort') }}</button>
          </div>

          <div class="grid grid-cols-2 gap-2">
            <div class="form-group">
              <label class="label">{{ $t('logic.nodeConfig.rules.operator') }}</label>
              <select
                :value="rule.operator || 'eq'"
                @change="updateConditionRow(i, 'operator', $event.target.value)"
                class="input text-xs"
              >
                <option v-for="op in CONDITION_OPERATOR_OPTIONS" :key="op.value" :value="op.value">{{ op.label }}</option>
              </select>
            </div>
            <div v-if="rule.operator === 'range'" class="form-group">
              <label class="label">{{ $t('logic.nodeConfig.rules.maxValue') }}</label>
              <input
                :value="rule.max ?? rule.value_to ?? ''"
                @input="updateConditionRow(i, 'max', $event.target.value)"
                class="input text-xs"
                :placeholder="$t('logic.nodeConfig.rules.maxPlaceholder')"
              />
            </div>
            <div v-else class="form-group">
              <label class="label">{{ $t('logic.nodeConfig.rules.compareValue') }}</label>
              <input
                :value="rule.value ?? ''"
                @input="updateConditionRow(i, 'value', $event.target.value)"
                class="input text-xs"
                :placeholder="rule.operator === 'regex' ? $t('logic.nodeConfig.rules.regexPlaceholder') : $t('logic.nodeConfig.rules.valuePlaceholder')"
              />
            </div>
          </div>

          <div v-if="rule.operator === 'range'" class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.rules.minValue') }}</label>
            <input
              :value="rule.min ?? rule.value ?? ''"
              @input="updateConditionRow(i, 'min', $event.target.value)"
              class="input text-xs"
              :placeholder="$t('logic.nodeConfig.rules.minPlaceholder')"
            />
          </div>

          <label v-if="isTextCondition(rule.operator)" class="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              :checked="!!rule.case_sensitive"
              @change="updateConditionRow(i, 'case_sensitive', $event.target.checked)"
              class="accent-teal-500"
            />
            <span class="text-xs text-slate-600 dark:text-slate-300">{{ $t('logic.nodeConfig.rules.caseSensitive') }}</span>
          </label>

          <div v-if="isValueMappingNode" class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.mapping.resultValue') }}</label>
            <input
              :value="rule.result ?? ''"
              @input="updateConditionRow(i, 'result', $event.target.value)"
              class="input text-xs"
              :placeholder="$t('logic.nodeConfig.mapping.resultPlaceholder')"
              data-testid="mapping-result"
            />
          </div>
        </div>

        <template v-if="isValueMappingNode">
          <label class="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              :checked="boolVal('has_default')"
              @change="e => { setBool('has_default', e.target.checked); emitUpdate() }"
              class="accent-teal-500"
              data-testid="mapping-has-default"
            />
            <span class="text-xs text-slate-600 dark:text-slate-300">{{ $t('logic.nodeConfig.mapping.hasDefault') }}</span>
          </label>
          <div v-if="boolVal('has_default')" class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.mapping.defaultValue') }}</label>
            <input
              v-model="localData.default_value"
              @change="emitUpdate"
              class="input text-sm"
              :placeholder="$t('logic.nodeConfig.mapping.defaultPlaceholder')"
              data-testid="mapping-default"
            />
          </div>
        </template>
      </div>
    </template>

    <!-- ── json_extractor / xml_extractor ───────────────────────────────── -->
    <template v-else-if="isExtractorNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- Preview: last received raw data -->
        <div class="form-group">
          <div class="section-label">{{ $t('logic.nodeConfig.extractor.receivedData') }}</div>
          <textarea
            :value="extractorPreview"
            readonly
            rows="7"
            class="input text-xs font-mono resize-y"
            style="background:#0f172a;color:#94a3b8"
            :placeholder="$t('logic.nodeConfig.extractor.noDataPlaceholder')"
            data-testid="extractor-preview"
          />
        </div>

        <ObjectVariablesEditor
          :key="node?.id"
          v-model="localData.variables"
          test-id-prefix="extractor"
          :hint="$t('logic.variables.extractorHint')"
          @update:model-value="emitUpdate"
        />
        <IssueList :issues="extractorIssues" />

        <!-- ── JSON Extractor: multi-output UI ──────────────────────────── -->
        <template v-if="node.type === 'json_extractor'">

          <!-- Legacy single-path: show upgrade banner -->
          <template v-if="localData.json_path && !jsonPaths.length">
            <div class="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-300">
              <p class="font-semibold mb-1">Legacy-Konfiguration</p>
              <p class="text-amber-400/80 mb-2">Pfad: <code class="font-mono">{{ localData.json_path }}</code></p>
              <button @click="migrateJsonToMultiPath" class="btn btn-sm bg-amber-600 hover:bg-amber-500 text-white text-xs px-2 py-1 rounded">
                Zu mehreren Ausgängen upgraden
              </button>
            </div>
          </template>

          <div @focusout="onExtractorControlsFocusOut">
          <!-- Multi-path path picker dropdown (one shared, fills active row) -->
          <div v-if="extractorPaths.length" class="form-group">
            <label class="label">
              {{ $t('logic.nodeConfig.extractor.selectPath') }}<span v-if="activeExtractorRow !== null" class="text-teal-400"> → Ausgang {{ activeExtractorRow + 1 }}</span>
            </label>
            <select @change="onExtractorPathSelect" class="input text-sm" data-testid="extractor-path-select">
              <option value="">{{ $t('logic.nodeConfig.extractor.pathPlaceholder') }}</option>
              <option v-for="p in extractorPaths" :key="p" :value="p">{{ p }}</option>
            </select>
            <p v-if="extractorPathsTruncated" class="text-xs text-amber-400/80 mt-1" data-testid="extractor-paths-truncated">
              {{ $t('logic.nodeConfig.extractor.pathListTruncated', { n: EXTRACTOR_MAX_PATHS }) }}
            </p>
          </div>
          <p v-if="extractorPreviewPruned" class="text-xs text-amber-400/80" data-testid="extractor-preview-pruned">
            {{ $t('logic.nodeConfig.extractor.previewPruned') }}
          </p>

          <!-- Output rows -->
          <div class="form-group">
            <div class="flex items-center justify-between mb-1">
              <span class="section-label">Ausgänge ({{ jsonPaths.length }})</span>
              <button
                @click="addJsonPath"
                class="w-6 h-6 flex items-center justify-center rounded text-teal-400 hover:bg-teal-400/10 font-bold text-lg leading-none"
                :title="$t('logic.nodeConfig.extractor.addOutput')"
              >+</button>
            </div>

            <div
              v-for="(entry, i) in jsonPaths" :key="i"
              @focusin="activeExtractorRow = i"
              class="extractor-output-row mt-2 p-2 rounded-lg border border-slate-700/50 flex flex-col gap-1"
              :style="extractorOutputRowStyle"
            >
              <div class="flex items-center gap-1">
                <span class="extractor-output-index text-xs font-mono w-5 shrink-0 text-center">{{ i + 1 }}</span>
                <input
                  :value="entry.label"
                  @input="updateJsonPath(i, 'label', $event.target.value)"
                  class="input text-xs flex-1"
                  :placeholder="$t('logic.nodeConfig.extractor.labelPlaceholder')"
                />
                <button
                  @click="removeJsonPath(i)"
                  class="extractor-output-remove w-5 h-5 flex items-center justify-center rounded hover:bg-red-400/10 text-base leading-none shrink-0"
                  :title="$t('logic.nodeConfig.extractor.removeOutput')"
                >−</button>
              </div>
              <input
                :value="entry.path"
                @input="updateJsonPath(i, 'path', $event.target.value)"
                @focus="activeExtractorRow = i"
                class="input text-xs font-mono w-full"
                :class="activeExtractorRow === i ? 'ring-1 ring-teal-500/60' : ''"
                :placeholder="$t('logic.nodeConfig.extractor.pathExample')"
                data-testid="extractor-path-input"
              />
              <VariablePathHelper
                :path="entry.path || ''"
                :resolved="extractorResolvedPath(i)"
                :obs-slots="extractorObsSlots"
                @insert="insertExtractorVariable('json', i, $event)"
              />
              <p v-if="jsonPathPreview(i) !== null" class="text-xs text-teal-400">
                ↳ {{ String(jsonPathPreview(i)) }}
              </p>
            </div>

            <p v-if="!jsonPaths.length && !localData.json_path" class="text-xs text-slate-500 mt-2 text-center py-2">
              Klicke <strong>+</strong> um Ausgänge hinzuzufügen.
            </p>
          </div>
          </div>
        </template>

        <!-- ── XML Extractor: multi-output UI ───────────────────────────── -->
        <template v-else>

          <!-- Legacy single-path: show upgrade banner -->
          <template v-if="localData.xml_path && !xmlPaths.length">
            <div class="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-300">
              <p class="font-semibold mb-1">{{ $t('logic.nodeConfig.extractor.legacyConfig') }}</p>
              <p class="text-amber-400/80 mb-2">{{ $t('logic.nodeConfig.extractor.pathLabel') }}: <code class="font-mono">{{ localData.xml_path }}</code></p>
              <button @click="migrateXmlToMultiPath" class="btn btn-sm bg-amber-600 hover:bg-amber-500 text-white text-xs px-2 py-1 rounded">
                {{ $t('logic.nodeConfig.extractor.upgradeToMultipleOutputs') }}
              </button>
            </div>
          </template>

          <div @focusout="onExtractorControlsFocusOut">
          <!-- Multi-path path picker dropdown (one shared, fills active row) -->
          <div v-if="extractorPaths.length" class="form-group">
            <label class="label">
              {{ $t('logic.nodeConfig.extractor.choosePath') }}<span v-if="activeExtractorRow !== null" class="text-teal-400"> → {{ $t('logic.nodeConfig.extractor.outputN', { n: activeExtractorRow + 1 }) }}</span>
            </label>
            <select @change="onExtractorPathSelect" class="input text-sm" data-testid="extractor-path-select">
              <option value="">{{ $t('logic.nodeConfig.extractor.pathPlaceholder') }}</option>
              <option v-for="p in extractorPaths" :key="p" :value="p">{{ p }}</option>
            </select>
          </div>

          <!-- Output rows -->
          <div class="form-group">
            <div class="flex items-center justify-between mb-1">
              <span class="section-label">{{ $t('logic.nodeConfig.extractor.outputsCount', { n: xmlPaths.length }) }}</span>
              <button
                @click="addXmlPath"
                class="w-6 h-6 flex items-center justify-center rounded text-teal-400 hover:bg-teal-400/10 font-bold text-lg leading-none"
                :title="$t('logic.nodeConfig.extractor.addOutput')"
              >+</button>
            </div>

            <div
              v-for="(entry, i) in xmlPaths" :key="i"
              @focusin="activeExtractorRow = i"
              class="extractor-output-row mt-2 p-2 rounded-lg border border-slate-700/50 flex flex-col gap-1"
              :style="extractorOutputRowStyle"
            >
              <div class="flex items-center gap-1">
                <span class="extractor-output-index text-xs font-mono w-5 shrink-0 text-center">{{ i + 1 }}</span>
                <input
                  :value="entry.label"
                  @input="updateXmlPath(i, 'label', $event.target.value)"
                  class="input text-xs flex-1"
                  :placeholder="$t('logic.nodeConfig.extractor.labelPlaceholder')"
                />
                <button
                  @click="removeXmlPath(i)"
                  class="extractor-output-remove w-5 h-5 flex items-center justify-center rounded hover:bg-red-400/10 text-base leading-none shrink-0"
                  :title="$t('logic.nodeConfig.extractor.removeOutput')"
                >−</button>
              </div>
              <input
                :value="entry.path"
                @input="updateXmlPath(i, 'path', $event.target.value)"
                @focus="activeExtractorRow = i"
                class="input text-xs font-mono w-full"
                :class="activeExtractorRow === i ? 'ring-1 ring-teal-500/60' : ''"
                :placeholder="$t('logic.nodeConfig.extractor.xmlPathPlaceholder')"
                data-testid="extractor-path-input"
              />
              <VariablePathHelper
                :path="entry.path || ''"
                :resolved="extractorResolvedPath(i)"
                :obs-slots="extractorObsSlots"
                @insert="insertExtractorVariable('xml', i, $event)"
              />
              <p v-if="xmlPathPreview(i) !== null" class="text-xs text-teal-400">
                ↳ {{ String(xmlPathPreview(i)) }}
              </p>
            </div>

            <p v-if="!xmlPaths.length && !localData.xml_path" class="text-xs text-slate-500 mt-2 text-center py-2">
              {{ $t('logic.nodeConfig.extractor.clickPlusToAddOutputs') }}
            </p>
          </div>
          </div>
        </template>
      </div>
    </template>

    <!-- ── substring_extractor ──────────────────────────────────────────── -->
    <template v-else-if="isSubstringExtractorNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- Modus -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.substr.modeLabel') }}</label>
          <select v-model="localData.mode" @change="emitUpdate" class="input text-sm" data-testid="substr-mode">
            <option value="rechts_von">{{ $t('logic.nodeConfig.substr.modes.rechts_von') }}</option>
            <option value="links_von">{{ $t('logic.nodeConfig.substr.modes.links_von') }}</option>
            <option value="zwischen">{{ $t('logic.nodeConfig.substr.modes.zwischen') }}</option>
            <option value="ausschneiden">{{ $t('logic.nodeConfig.substr.modes.ausschneiden') }}</option>
            <option value="regex">{{ $t('logic.nodeConfig.substr.modes.regex') }}</option>
          </select>
        </div>

        <!-- Fields: links_von / rechts_von -->
        <template v-if="localData.mode === 'links_von' || localData.mode === 'rechts_von'">
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.searchLabel') }}</label>
            <input v-model="localData.search" @change="emitUpdate" class="input text-sm font-mono"
              :placeholder="$t('logic.nodeConfig.substr.searchPlaceholder')" data-testid="substr-search" />
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.occurrenceLabel') }}</label>
            <select v-model="localData.occurrence" @change="emitUpdate" class="input text-sm">
              <option value="first">{{ $t('logic.nodeConfig.substr.first') }}</option>
              <option value="last">{{ $t('logic.nodeConfig.substr.last') }}</option>
            </select>
          </div>
        </template>

        <!-- Fields: zwischen -->
        <template v-else-if="localData.mode === 'zwischen'">
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.startMarker') }}</label>
            <input v-model="localData.start_marker" @change="emitUpdate" class="input text-sm font-mono"
              :placeholder="$t('logic.nodeConfig.substr.startMarkerPlaceholder')" data-testid="substr-start-marker" />
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.endMarker') }}</label>
            <input v-model="localData.end_marker" @change="emitUpdate" class="input text-sm font-mono"
              :placeholder="$t('logic.nodeConfig.substr.endMarkerPlaceholder')" data-testid="substr-end-marker" />
          </div>
        </template>

        <!-- Fields: ausschneiden -->
        <template v-else-if="localData.mode === 'ausschneiden'">
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.startPos') }}</label>
            <input v-model.number="localData.start" @change="emitUpdate" type="number" min="0"
              class="input text-sm" data-testid="substr-start" />
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.length') }}</label>
            <input v-model.number="localData.length" @change="emitUpdate" type="number" min="-1"
              class="input text-sm" data-testid="substr-length" />
          </div>
        </template>

        <!-- Fields: regex -->
        <template v-else-if="localData.mode === 'regex'">
          <div class="form-group">
            <label class="label">
              {{ $t('logic.nodeConfig.substr.regexPattern') }}
              <a :href="substringRegex101Url" target="_blank" rel="noopener"
                class="ml-2 text-teal-400 underline text-xs" :title="$t('logic.nodeConfig.substr.regexOpen')">
                ↗ regex101.com
              </a>
            </label>
            <input v-model="localData.pattern" @change="emitUpdate" class="input text-sm font-mono"
              :placeholder="$t('logic.nodeConfig.substr.regexPlaceholder')" data-testid="substr-pattern" />
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.flags') }}</label>
            <input v-model="localData.flags" @change="emitUpdate" class="input text-sm font-mono"
              placeholder="i" data-testid="substr-flags" />
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.substr.group') }}</label>
            <input v-model.number="localData.group" @change="emitUpdate" type="number" min="0"
              class="input text-sm" data-testid="substr-group" />
          </div>
        </template>

        <!-- Test: empfangene Daten oder manuelle Eingabe -->
        <div class="form-group">
          <div class="section-label">{{ $t('logic.nodeConfig.substr.testSection') }}</div>
          <textarea
            v-model="substrTestInput"
            rows="5"
            class="input text-xs font-mono resize-y"
            style="background:#0f172a;color:#94a3b8"
            :placeholder="extractorPreview || $t('logic.nodeConfig.substr.testPlaceholder')"
            data-testid="substr-test-input"
          />
          <p v-if="substrTestResult !== null" class="text-xs text-teal-400 mt-1" data-testid="substr-test-result">
            ↳ {{ String(substrTestResult) }}
          </p>
          <p v-else-if="substrTestInput || extractorPreview" class="text-xs text-slate-500 mt-1">
            {{ $t('logic.nodeConfig.substr.noMatch') }}
          </p>
        </div>
      </div>
    </template>

    <!-- ── iCalendar ──────────────────────────────────────────────────────── -->
    <template v-else-if="isICalNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <!-- URL -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.ical.urlLabel') }}</label>
          <input v-model="localData.url" type="text" class="input text-sm"
            placeholder="https://example.com/calendar.ics"
            @change="emitUpdate" data-testid="ical-url" />
          <VariablePathHelper :path="localData.url || ''" :obs-slots="blockObsSlots" @insert="appendVariable('url', $event)" />
          <p class="text-xs text-slate-500 mt-1">{{ $t('logic.variables.urlHint') }}</p>
        </div>
        <ObjectVariablesEditor :key="node?.id" v-model="localData.variables" test-id-prefix="ical" @update:model-value="emitUpdate" />

        <!-- Refresh interval -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.ical.refreshLabel') }}</label>
          <input v-model.number="localData.refresh_interval_min" type="number" min="1"
            class="input text-sm" @change="emitUpdate" data-testid="ical-refresh" />
          <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.ical.refreshHint') }}</p>
        </div>

        <!-- Maximum payload size -->
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.ical.maxPayloadSizeLabel') }}</label>
          <input v-model.number="localData.max_payload_size_mb" type="number" min="1" max="50" step="1"
            class="input text-sm"
            @change="emitBoundedUpdate('max_payload_size_mb', ICAL_PAYLOAD_SIZE_SCHEMA)"
            data-testid="ical-max-payload-size" />
          <p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.ical.maxPayloadSizeHint') }}</p>
        </div>

        <!-- RAW output info -->
        <p class="text-xs text-slate-400">
          {{ $t('logic.nodeConfig.ical.rawInfo') }}
        </p>

        <!-- Filter list -->
        <div class="section-label flex items-center justify-between">
          <span>{{ $t('logic.nodeConfig.ical.filtersSection') }}</span>
          <button @click="icalAddFilter" class="btn-secondary btn-sm text-teal-400"
            data-testid="ical-add-filter">{{ $t('logic.nodeConfig.ical.addFilter') }}</button>
        </div>

        <div v-if="icalFilters.length === 0" class="text-xs text-slate-500 italic">
          {{ $t('logic.nodeConfig.ical.noFilters') }}
        </div>

        <div v-for="(flt, i) in icalFilters" :key="i"
          class="border border-slate-700 rounded-lg p-3 flex flex-col gap-2 bg-slate-900/40">

          <div class="flex items-center justify-between mb-1">
            <span class="text-xs font-semibold text-teal-400">{{ $t('logic.nodeConfig.ical.filterN', { n: i + 1 }) }}</span>
            <button @click="icalRemoveFilter(i)"
              class="text-xs text-red-400 hover:text-red-300"
              :data-testid="`ical-remove-filter-${i}`">{{ $t('logic.nodeConfig.ical.remove') }}</button>
          </div>

          <!-- Name -->
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.ical.nameLabel') }}</label>
            <input :value="flt.name" @input="icalUpdateFilter(i, 'name', $event.target.value)"
              @change="emitUpdate" type="text" class="input text-sm"
              :placeholder="$t('logic.nodeConfig.ical.namePlaceholder')" :data-testid="`ical-filter-name-${i}`" />
          </div>

          <!-- AND / OR toggle -->
          <div class="flex items-center gap-2">
            <span class="text-xs text-slate-400">{{ $t('logic.nodeConfig.ical.linkLogic') }}</span>
            <button
              @click="icalUpdateFilter(i, 'field_logic', 'or')"
              :class="['px-2 py-0.5 rounded text-xs font-semibold transition-colors',
                (flt.field_logic || 'or') === 'or'
                  ? 'bg-teal-600 text-white'
                  : 'bg-slate-700 text-slate-400 hover:bg-slate-600']"
              :data-testid="`ical-filter-logic-or-${i}`">{{ $t('logic.nodeConfig.ical.or') }}</button>
            <button
              @click="icalUpdateFilter(i, 'field_logic', 'and')"
              :class="['px-2 py-0.5 rounded text-xs font-semibold transition-colors',
                flt.field_logic === 'and'
                  ? 'bg-teal-600 text-white'
                  : 'bg-slate-700 text-slate-400 hover:bg-slate-600']"
              :data-testid="`ical-filter-logic-and-${i}`">{{ $t('logic.nodeConfig.ical.and') }}</button>
          </div>

          <!-- Per-field patterns -->
          <div v-for="field in [
              { key: 'summary_pattern',     label: t('logic.nodeConfig.ical.summaryLabel'),     placeholder: t('logic.nodeConfig.ical.summaryPlaceholder') },
              { key: 'location_pattern',    label: t('logic.nodeConfig.ical.locationLabel'),    placeholder: t('logic.nodeConfig.ical.locationPlaceholder') },
              { key: 'description_pattern', label: t('logic.nodeConfig.ical.descriptionLabel'), placeholder: t('logic.nodeConfig.ical.descriptionPlaceholder') },
            ]" :key="field.key" class="form-group">
            <label class="label text-slate-400">{{ field.label }}</label>
            <input
              :value="flt[field.key] || ''"
              @input="icalUpdateFilter(i, field.key, $event.target.value)"
              @change="emitUpdate"
              type="text" class="input text-sm font-mono"
              :placeholder="field.placeholder + ' ' + $t('logic.nodeConfig.ical.ignoreEmpty')"
              :data-testid="`ical-filter-${field.key}-${i}`" />
          </div>
          <p class="text-xs text-slate-500 -mt-1">{{ $t('logic.nodeConfig.ical.reSyntax') }}</p>

          <!-- Case sensitive -->
          <label class="flex items-center gap-2 cursor-pointer">
            <input type="checkbox"
              :checked="!!flt.case_sensitive"
              @change="icalUpdateFilter(i, 'case_sensitive', $event.target.checked)"
              class="accent-teal-500" :data-testid="`ical-filter-case-${i}`" />
            <span class="text-xs text-slate-300">{{ $t('logic.nodeConfig.ical.caseSensitive') }}</span>
          </label>

          <!-- Output port summary -->
          <div class="text-xs text-slate-500 mt-1 font-mono leading-relaxed">
            {{ $t('logic.nodeConfig.ical.outputs', { i }) }}
          </div>
        </div>
      </div>
    </template>

    <!-- ── wake_on_lan: MAC validation ─────────────────────────────────── -->
    <template v-else-if="isWakeOnLanNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.triggerMode.label') }}</label>
          <select
            :value="triggerModeValue"
            class="input text-sm"
            @change="onTriggerModeChange"
            data-testid="wol-trigger-mode"
          >
            <option value="event">{{ $t('logic.nodeConfig.triggerMode.event') }}</option>
            <option value="edge">{{ $t('logic.nodeConfig.triggerMode.edge') }}</option>
          </select>
          <p class="text-xs text-slate-500 mt-1">{{ $t(`logic.nodeConfig.triggerMode.${triggerModeValue}Hint`) }}</p>
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.wake_on_lan.mac_address') }}</label>
          <input
            v-model="localData.mac_address"
            type="text"
            :class="['input text-sm font-mono', macAddressError ? 'border-red-500 focus:ring-red-500' : '']"
            placeholder="AA:BB:CC:DD:EE:FF"
            @change="emitUpdate"
            data-testid="wol-mac-address"
          />
          <p v-if="macAddressError" class="text-xs text-red-400 mt-1">{{ macAddressError }}</p>
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.wake_on_lan.broadcast_ip') }}</label>
          <input
            v-model="localData.broadcast_ip"
            type="text"
            :class="['input text-sm font-mono', broadcastIpError ? 'border-red-500 focus:ring-red-500' : '']"
            placeholder="255.255.255.255"
            @change="emitUpdate"
            data-testid="wol-broadcast-ip"
          />
          <p v-if="broadcastIpError" class="text-xs text-red-400 mt-1">{{ broadcastIpError }}</p>
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.wake_on_lan.port') }}</label>
          <input
            v-model.number="localData.port"
            type="number"
            min="1"
            max="65535"
            :class="['input text-sm', portError ? 'border-red-500 focus:ring-red-500' : '']"
            @change="emitUpdate"
            data-testid="wol-port"
          />
          <p v-if="portError" class="text-xs text-red-400 mt-1">{{ portError }}</p>
        </div>
      </div>
    </template>

    <!-- ── host_check: host + timeout + count ─────────────────────────── -->
    <template v-else-if="isHostCheckNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.triggerMode.label') }}</label>
          <select
            :value="triggerModeValue"
            class="input text-sm"
            @change="onTriggerModeChange"
            data-testid="hc-trigger-mode"
          >
            <option value="event">{{ $t('logic.nodeConfig.triggerMode.event') }}</option>
            <option value="edge">{{ $t('logic.nodeConfig.triggerMode.edge') }}</option>
          </select>
          <p class="text-xs text-slate-500 mt-1">{{ $t(`logic.nodeConfig.triggerMode.${triggerModeValue}Hint`) }}</p>
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.host_check.host') }}</label>
          <input
            v-model="localData.host"
            type="text"
            class="input text-sm font-mono"
            :placeholder="$t('logic.nodeConfig.host_check.hostPlaceholder')"
            @change="emitUpdate"
            data-testid="hc-host"
          />
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.host_check.timeout_s') }}</label>
          <input
            v-model.number="localData.timeout_s"
            type="number"
            min="1"
            max="30"
            class="input text-sm"
            @change="emitUpdate"
            data-testid="hc-timeout"
          />
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.host_check.count') }}</label>
          <input
            v-model.number="localData.count"
            type="number"
            min="1"
            max="10"
            class="input text-sm"
            @change="emitUpdate"
            data-testid="hc-count"
          />
        </div>
      </div>
    </template>

    <!-- ── message_archive: archive selection by display name ────────────── -->
    <template v-else-if="isMessageArchiveNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.messageArchive.archive') }}</label>
          <select v-model="localData.archive_id" class="input text-sm" @change="emitUpdate">
            <option value="">{{ $t('logic.nodeConfig.messageArchive.selectArchive') }}</option>
            <option v-for="archive in messageArchives" :key="archive.id" :value="archive.id">
              {{ archive.name || archive.id }}
            </option>
            <option v-if="selectedMessageArchiveMissing" :value="localData.archive_id">
              {{ $t('logic.nodeConfig.messageArchive.missingArchive') }}
            </option>
          </select>
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.messageArchive.type') }}</label>
            <select v-model="localData.type" class="input text-sm" @change="emitUpdate">
              <option v-for="type in MESSAGE_TYPE_OPTIONS" :key="type" :value="type">
                {{ $t(`messageArchives.types.${type}`) }}
              </option>
            </select>
          </div>
          <div class="form-group">
            <label class="label">{{ $t('logic.nodeConfig.messageArchive.severity') }}</label>
            <select v-model="localData.severity" class="input text-sm" @change="emitUpdate">
              <option v-for="severity in MESSAGE_SEVERITY_OPTIONS" :key="severity" :value="severity">
                {{ $t(`messageArchives.severities.${severity}`) }}
              </option>
            </select>
          </div>
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.messageArchive.title') }}</label>
          <input
            v-model="localData.title"
            class="input text-sm"
            :placeholder="$t('logic.nodeConfig.messageArchive.titlePlaceholder')"
            data-testid="message-archive-title"
            @change="emitUpdate"
          />
          <VariablePathHelper :path="localData.title || ''" :obs-slots="blockObsSlots" @insert="appendVariable('title', $event)" />
        </div>

        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.messageArchive.message') }}</label>
          <textarea
            v-model="localData.message"
            class="input text-sm min-h-24 resize-y"
            :placeholder="$t('logic.nodeConfig.messageArchive.messagePlaceholder')"
            @change="emitUpdate"
          />
          <VariablePathHelper :path="localData.message || ''" :obs-slots="blockObsSlots" @insert="appendVariable('message', $event)" />
        </div>
        <ObjectVariablesEditor :key="node?.id" v-model="localData.variables" test-id-prefix="archive" :hint="$t('logic.variables.textHint')" @update:model-value="emitUpdate" />
      </div>
    </template>

    <template v-else-if="isNotifyMessageNode">
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.notification.adapter') }}</label>
          <select v-model="localData.adapter_instance_id" class="input text-sm" @change="onNotificationAdapterChange">
            <option value="">{{ $t('logic.nodeConfig.notification.selectAdapter') }}</option>
            <option v-for="instance in messageAdapters" :key="instance.id" :value="instance.id">{{ instance.name }}</option>
          </select>
        </div>
        <div class="form-group">
          <label class="label">{{ $t('logic.nodeConfig.notification.targets') }}</label>
          <label v-for="target in notificationTargets" :key="target.key" class="flex items-center gap-2 text-sm">
            <input type="checkbox" :checked="notificationTargetSelected(target)" @change="toggleNotificationTarget(target, $event.target.checked)" />
            <span>{{ target.key }}</span>
          </label>
          <p v-if="localData.adapter_instance_id && !notificationTargets.length" class="text-xs text-amber-500">{{ $t('logic.nodeConfig.notification.noTargets') }}</p>
        </div>
        <div class="form-group"><label class="label">{{ $t('logic.nodeConfig.notification.title') }}</label><input v-model="localData.title" class="input text-sm" @change="emitUpdate" /><VariablePathHelper :path="localData.title || ''" :obs-slots="blockObsSlots" @insert="appendVariable('title', $event)" /></div>
        <div class="form-group"><label class="label">{{ $t('logic.nodeConfig.notification.fallback') }}</label><textarea v-model="localData.message" class="input text-sm min-h-24" @change="emitUpdate" /><VariablePathHelper :path="localData.message || ''" :obs-slots="blockObsSlots" @insert="appendVariable('message', $event)" /><p class="text-xs text-slate-500 mt-1">{{ $t('logic.nodeConfig.notification.placeholders') }}</p></div>
        <ObjectVariablesEditor :key="node?.id" v-model="localData.variables" test-id-prefix="notify" :hint="$t('logic.variables.textHint')" @update:model-value="emitUpdate" />
        <PushoverOptionsFields
          v-if="hasPushoverTarget(localData.providers)"
          :key="`pushover-${node?.id}`"
          v-model:priority="localData.priority"
          :options="localData"
          url-from-input
          :hint="$t('logic.nodeConfig.notification.pushoverInputsHint')"
          @change="emitUpdate"
        />
      </div>
    </template>

    <template v-else-if="isCommentNode">
      <div class="flex-1 overflow-hidden p-4 flex flex-col gap-2">
        <p class="text-xs text-slate-500 shrink-0">{{ nodeDescription(nodeDef) }}</p>
        <label class="label shrink-0">{{ $t('logic.nodeConfig.comment.text') }}</label>
        <textarea
          v-model="localData.text"
          class="input text-sm flex-1 resize-none"
          :placeholder="$t('logic.nodeConfig.comment.textPlaceholder')"
          data-testid="comment-text"
          @change="emit('update', { text: localData.text })"
        />
      </div>
    </template>

    <!-- ── All other node types: generic rendering ─────────────────────── -->
    <template v-else>
      <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4">
        <p v-if="nodeDef?.legacy" class="rounded border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-600 dark:text-amber-300">{{ $t('logic.nodeConfig.notification.legacy') }}</p>
        <p v-if="nodeDef?.description" class="text-xs text-slate-500">{{ nodeDescription(nodeDef) }}</p>
        <template v-if="nodeDef?.config_schema">
          <div v-for="(schema, key) in configFields" :key="key" class="form-group">
            <label class="label">{{ fieldLabel(nodeDef?.type, key, schema.label) }}</label>
            <textarea v-if="schema.type === 'string' && key === 'script'"
              v-model="localData[key]" rows="6"
              class="input text-xs font-mono resize-y" @change="emitUpdate" />
            <select v-else-if="schema.enum"
              :value="enumDisplayValue(key, schema)"
              class="input text-sm" @change="onSchemaEnumChange(key, $event)">
              <!-- A configured setting the schema does not list — an explicit
                   null, or one from a newer version — needs an option of its
                   own: a <select> whose value matches no option falls back to
                   showing the first one, which would claim a setting that is
                   not active. -->
              <option v-if="enumDisplayValue(key, schema) === ''" value="" disabled>
                {{ $t('logic.nodeConfig.common.unsetEnum') }}
              </option>
              <option v-for="opt in schema.enum" :key="opt" :value="opt">{{ enumOptionLabel(nodeDef?.type, key, opt) }}</option>
            </select>
            <select v-else-if="typedValueKind(schema) === 'bool'"
              :value="normaliseTypedValue(configuredValue(key, schema), 'bool')"
              class="input text-sm" @change="onBooleanFieldChange(key, $event)">
              <option value="true">{{ $t('logic.nodeConfig.common.boolTrue') }}</option>
              <option value="false">{{ $t('logic.nodeConfig.common.boolFalse') }}</option>
            </select>
            <input v-else-if="typedValueKind(schema) === 'number'"
              type="number" step="any"
              :value="normaliseTypedValue(configuredValue(key, schema), 'number')"
              class="input text-sm" @change="onTypedValueChange(key, schema, $event)" />
            <input v-else-if="schema.type === 'boolean'"
              type="checkbox" :checked="schemaBooleanChecked(key, schema)"
              class="text-sm" @change="onSchemaBooleanChange(key, $event)" />
            <!-- Every remaining typed value field, not just data_type 'string':
                 an unrecognised type is passed through uncoerced by the
                 executor and may still be a list or object, which the generic
                 v-model input below would scalarize. -->
            <input v-else-if="schema.value_type_field"
              type="text"
              :value="normaliseTypedValue(configuredValue(key, schema), typedValueKind(schema))"
              class="input text-sm" @change="onTypedValueChange(key, schema, $event)" />
            <input v-else
              v-model="localData[key]"
              :type="schema.subtype === 'password' ? 'password' : ['number', 'integer'].includes(schema.type) ? 'number' : 'text'"
              :min="schema.min ?? schema.minimum"
              :max="schema.max ?? schema.maximum"
              :step="schema.step ?? (schema.type === 'integer' ? 1 : schema.type === 'number' ? 'any' : undefined)"
              class="input text-sm" @change="onSchemaFieldChange(key, schema)" />
            <p v-if="node?.type === 'datetime' && key === 'custom_format'" class="text-xs text-slate-500 mt-1">
              {{ $t('logic.nodeConfig.datetime.tokens') }}
            </p>
          </div>

        </template>
      </div>
    </template>

    </template>

    <DebugInspector
      v-if="debugMode && panelTab === 'debug'"
      :inputs="debugInputs"
      :outputs="debugOutputs"
      :output-labels="debugOutputLabels"
      :metadata="debugMetadata"
      :has-overrides="hasDebugOverrides"
      :can-fire="node.type === 'timer_cron'"
      :fire-disabled="fireDisabled"
      :fire-disabled-hint="fireDisabledHint"
      @fire-trigger="emit('fire-trigger', node.id)"
      @set-override="(inputId, text) => emit('set-override', inputId, text)"
      @clear-override="inputId => emit('clear-override', inputId)"
      @clear-all="emit('clear-all')"
    />

  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useI18n } from 'vue-i18n'
import { adapterApi, dpApi, logicApi, messageArchivesApi, searchApi, securityApi } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { getAutoContrastText } from '@/utils/colorContrast'
import ObjectVariablesEditor from './ObjectVariablesEditor.vue'
import VariablePathHelper from './VariablePathHelper.vue'
import { normaliseObjectVariables, configuredObsSlots, VARIABLE_BLOCK_TYPES } from '@/utils/logicVariables'
import IssueList from './IssueList.vue'
import { EXTRACTOR_MAX_PATHS, collectJsonPaths, extractorOutputLabels, parseExtractorJson } from '@/utils/logicExtractorOutputs'
import { hemsOutputLabels } from '@/utils/logicHemsOutputs'
import { isPythonTruthy } from '@/utils/logicBooleans'
import { coercedValueText } from '@/utils/logicTypedValue'
import { useResizablePanel } from '@/composables/useResizablePanel'
import HelpButton from '@/components/ui/HelpButton.vue'
import DebugInspector from './DebugInspector.vue'
import PushoverOptionsFields from '@/components/notifications/PushoverOptionsFields.vue'
import { hasPushoverTarget } from '@/utils/pushoverOptions'
import HemsSurplusConfig from './HemsSurplusConfig.vue'
import MathRulesConfig from './MathRulesConfig.vue'

const { t, te } = useI18n()
const auth = useAuthStore()

const { width: panelWidth, isResizing: isResizingPanel, startResize: startPanelResize } =
  useResizablePanel({ storageKey: 'obs.logic.nodeConfigPanelWidth', defaultWidth: 288, min: 260, max: 800 })

const props = defineProps({
  node:              { type: Object,  default: null },
  nodeTypes:         { type: Array,   default: () => [] },
  nodeOutputs:       { type: Object,  default: () => ({}) },
  debugMode:         { type: Boolean, default: false },
  debugInputs:       { type: Array,   default: () => [] },
  debugOutputs:      { type: Object,  default: () => ({}) },
  debugMetadata:     { type: Object,  default: null },
  fireDisabled:      { type: Boolean, default: false },
  fireDisabledHint:  { type: String,  default: '' },
  hasDebugOverrides: { type: Boolean, default: false },
})
const emit = defineEmits(['update', 'close', 'set-override', 'clear-override', 'clear-all', 'fire-trigger'])

const EXTRACTOR_OUTPUT_BG = 'rgba(30, 41, 59, 0.6)'
const EXTRACTOR_OUTPUT_FG = getAutoContrastText(EXTRACTOR_OUTPUT_BG)
const extractorOutputRowStyle = {
  '--extractor-output-bg': EXTRACTOR_OUTPUT_BG,
  '--extractor-output-fg': EXTRACTOR_OUTPUT_FG,
}

// ── State ──────────────────────────────────────────────────────────────────
const localData          = ref({})
const dpSearch           = ref('')
const dpResults          = ref([])
const activeTab          = ref('connection')
// Outer pane switch (issue #1128): 'debug' can only occur while debug mode is
// on. Enabling debug mode jumps to the debug values, disabling it returns to
// the settings; a manual choice then sticks across block selections.
// `activeTab` stays the setting sub-tab of DataPoint blocks.
const panelTab           = ref(props.debugMode ? 'debug' : 'settings')
const valueMapPreset     = ref('')
const valueMapCustom     = ref('')
const valueMapCustomError = ref('')
const sequenceDpResults = ref([])
const sequenceSearches = ref([])
const sequenceSearchDrafts = ref([])
const sequenceSearchNodeId = ref(null)
const urlTargetChecking = ref(false)
const urlTargetSaving = ref(false)
const urlTargetDecision = ref(null)
const urlTargetMsg = ref(null)
const messageArchives = ref([])
const messageAdapters = ref([])
const MESSAGE_TYPE_OPTIONS = ['automation', 'notification', 'system', 'security', 'adapter', 'diagnostic']
const MESSAGE_SEVERITY_OPTIONS = ['info', 'success', 'warning', 'error', 'critical']
const ICAL_PAYLOAD_SIZE_SCHEMA = { type: 'integer', min: 1, max: 50 }

function normaliseIcalPayloadSize(rawValue) {
  if (typeof rawValue === 'boolean' || rawValue === null || rawValue === undefined) return 2
  let value
  if (typeof rawValue === 'number') {
    value = rawValue
  } else if (typeof rawValue === 'string' && /^[+-]?\d+$/.test(rawValue.trim())) {
    value = Number(rawValue)
  } else {
    return 2
  }
  if (!Number.isFinite(value)) return 2
  return Math.min(50, Math.max(1, Math.trunc(value)))
}

const CONDITION_OPERATOR_OPTIONS = computed(() => [
  { value: 'eq',          label: t('logic.nodeConfig.rules.operators.eq') },
  { value: 'ne',          label: t('logic.nodeConfig.rules.operators.ne') },
  { value: 'gt',          label: t('logic.nodeConfig.rules.operators.gt') },
  { value: 'lt',          label: t('logic.nodeConfig.rules.operators.lt') },
  { value: 'gte',         label: t('logic.nodeConfig.rules.operators.gte') },
  { value: 'lte',         label: t('logic.nodeConfig.rules.operators.lte') },
  { value: 'range',       label: t('logic.nodeConfig.rules.operators.range') },
  { value: 'text_eq',     label: t('logic.nodeConfig.rules.operators.text_eq') },
  { value: 'contains',    label: t('logic.nodeConfig.rules.operators.contains') },
  { value: 'starts_with', label: t('logic.nodeConfig.rules.operators.starts_with') },
  { value: 'ends_with',   label: t('logic.nodeConfig.rules.operators.ends_with') },
  { value: 'regex',       label: t('logic.nodeConfig.rules.operators.regex') },
])

// ── Value Map Presets ──────────────────────────────────────────────────────
const VALUE_MAP_PRESETS = computed(() => [
  { key: '',            label: t('logic.nodeConfig.transform.noMapping'),            map: null },
  { key: 'num_invert',  label: t('logic.nodeConfig.transform.mapPresetNumInvert'),   map: { '0': '1', '1': '0' } },
  { key: 'bool_onoff',  label: t('logic.nodeConfig.transform.mapPresetBoolOnOff'),   map: { 'true': 'on', 'false': 'off' } },
  { key: 'onoff_bool',  label: t('logic.nodeConfig.transform.mapPresetOnOffBool'),   map: { 'on': 'true', 'off': 'false' } },
  { key: 'num_onoff',   label: t('logic.nodeConfig.transform.mapPresetNumOnOff'),    map: { '0': 'off', '1': 'on' } },
  { key: 'onoff_num',   label: t('logic.nodeConfig.transform.mapPresetOnOffNum'),    map: { 'off': '0', 'on': '1' } },
  { key: 'custom',      label: t('logic.nodeConfig.transform.customJson'),            map: null },
])

// ── Formula Presets ────────────────────────────────────────────────────────
const MULTIPLY_PRESETS = computed(() => [
  { f: 'x * 86400',  label: t('logic.nodeConfig.presets.mul86400') },
  { f: 'x * 3600',   label: t('logic.nodeConfig.presets.mul3600')  },
  { f: 'x * 1440',   label: t('logic.nodeConfig.presets.mul1440')  },
  { f: 'x * 1000',   label: t('logic.nodeConfig.presets.mul1000')  },
  { f: 'x * 100',    label: t('logic.nodeConfig.presets.mul100')   },
  { f: 'x * 60',     label: t('logic.nodeConfig.presets.mul60')    },
  { f: 'x * 10',     label: t('logic.nodeConfig.presets.mul10')    },
])
const DIVIDE_PRESETS = computed(() => [
  { f: 'round(x / 10, 1)',    label: t('logic.nodeConfig.presets.div10')   },
  { f: 'x / 60',              label: t('logic.nodeConfig.presets.div60')   },
  { f: 'round(x / 100, 2)',   label: t('logic.nodeConfig.presets.div100')  },
  { f: 'round(x / 1000, 3)',  label: t('logic.nodeConfig.presets.div1000') },
  { f: 'x / 1440',            label: t('logic.nodeConfig.presets.div1440') },
  { f: 'x / 3600',            label: t('logic.nodeConfig.presets.div3600') },
  { f: 'x / 86400',           label: t('logic.nodeConfig.presets.div86400') },
])
const ALL_PRESETS = computed(() => [...MULTIPLY_PRESETS.value, ...DIVIDE_PRESETS.value])

// ── Cron Presets ───────────────────────────────────────────────────────────
const CRON_PRESETS_INTERVAL = computed(() => [
  { expr: '* * * * *',      label: t('logic.nodeConfig.cron.presets.everyMinute') },
  { expr: '*/5 * * * *',    label: t('logic.nodeConfig.cron.presets.every5Min')   },
  { expr: '*/10 * * * *',   label: t('logic.nodeConfig.cron.presets.every10Min')  },
  { expr: '*/15 * * * *',   label: t('logic.nodeConfig.cron.presets.every15Min')  },
  { expr: '*/30 * * * *',   label: t('logic.nodeConfig.cron.presets.every30Min')  },
])
const CRON_PRESETS_HOURLY = computed(() => [
  { expr: '0 * * * *',     label: t('logic.nodeConfig.cron.presets.everyHour')    },
  { expr: '0 */2 * * *',   label: t('logic.nodeConfig.cron.presets.every2Hours')  },
  { expr: '0 */4 * * *',   label: t('logic.nodeConfig.cron.presets.every4Hours')  },
  { expr: '0 */6 * * *',   label: t('logic.nodeConfig.cron.presets.every6Hours')  },
  { expr: '0 */12 * * *',  label: t('logic.nodeConfig.cron.presets.every12Hours') },
])
const CRON_PRESETS_DAILY = computed(() => [
  { expr: '0 0 * * *',       label: t('logic.nodeConfig.cron.presets.daily0000')      },
  { expr: '0 6 * * *',       label: t('logic.nodeConfig.cron.presets.daily0600')      },
  { expr: '0 7 * * *',       label: t('logic.nodeConfig.cron.presets.daily0700')      },
  { expr: '0 8 * * *',       label: t('logic.nodeConfig.cron.presets.daily0800')      },
  { expr: '0 9 * * *',       label: t('logic.nodeConfig.cron.presets.daily0900')      },
  { expr: '0 12 * * *',      label: t('logic.nodeConfig.cron.presets.daily1200')      },
  { expr: '0 17 * * *',      label: t('logic.nodeConfig.cron.presets.daily1700')      },
  { expr: '0 18 * * *',      label: t('logic.nodeConfig.cron.presets.daily1800')      },
  { expr: '0 22 * * *',      label: t('logic.nodeConfig.cron.presets.daily2200')      },
  { expr: '0 6,18 * * *',    label: t('logic.nodeConfig.cron.presets.daily0618')      },
  { expr: '0 8,12,18 * * *', label: t('logic.nodeConfig.cron.presets.daily081218')    },
  { expr: '0 6 * * 1-5',     label: t('logic.nodeConfig.cron.presets.weekdays0600')   },
  { expr: '0 7 * * 1-5',     label: t('logic.nodeConfig.cron.presets.weekdays0700')   },
  { expr: '0 9 * * 1-5',     label: t('logic.nodeConfig.cron.presets.weekdays0900')   },
  { expr: '0 8-17 * * 1-5',  label: t('logic.nodeConfig.cron.presets.weekdaysHourly') },
])
const CRON_PRESETS_OTHER = computed(() => [
  { expr: '0 9 * * 1',    label: t('logic.nodeConfig.cron.presets.mondays0900')      },
  { expr: '0 0 * * 0',    label: t('logic.nodeConfig.cron.presets.sundaysMidnight')  },
  { expr: '0 0 * * 1',    label: t('logic.nodeConfig.cron.presets.mondaysMidnight')  },
  { expr: '0 0 1 * *',    label: t('logic.nodeConfig.cron.presets.monthly1st')        },
  { expr: '0 0 15 * *',   label: t('logic.nodeConfig.cron.presets.monthly15th')       },
  { expr: '0 0 1 1 *',    label: t('logic.nodeConfig.cron.presets.yearlyJan')         },
  { expr: '0 0 1 4 *',    label: t('logic.nodeConfig.cron.presets.yearlyApr')         },
  { expr: '0 0 1 10 *',   label: t('logic.nodeConfig.cron.presets.yearlyOct')         },
])
const ALL_CRON_PRESETS = computed(() => [
  ...CRON_PRESETS_INTERVAL.value,
  ...CRON_PRESETS_HOURLY.value,
  ...CRON_PRESETS_DAILY.value,
  ...CRON_PRESETS_OTHER.value,
])

// ── Cron field state ───────────────────────────────────────────────────────
// The second comes first (#1567); left empty, the expression has 5 fields (second 0).
const cronFields = ref([
  { key: 'sec',     value: '',  placeholder: '0' },
  { key: 'min',     value: '0', placeholder: '0' },
  { key: 'hour',    value: '7', placeholder: '*' },
  { key: 'day',     value: '*', placeholder: '*' },
  { key: 'month',   value: '*', placeholder: '*' },
  { key: 'weekday', value: '*', placeholder: '*' },
])

const CRON_FIELD_LABELS = computed(() => [
  { key: 'sec',     label: t('logic.nodeConfig.cron.fields.sec'),     placeholder: '0', hint: '0–59'                                        },
  { key: 'min',     label: t('logic.nodeConfig.cron.fields.min'),     placeholder: '0', hint: '0–59'                                        },
  { key: 'hour',    label: t('logic.nodeConfig.cron.fields.hour'),    placeholder: '*', hint: '0–23'                                        },
  { key: 'day',     label: t('logic.nodeConfig.cron.fields.day'),     placeholder: '*', hint: '1–31'                                        },
  { key: 'month',   label: t('logic.nodeConfig.cron.fields.month'),   placeholder: '*', hint: '1–12'                                        },
  { key: 'weekday', label: t('logic.nodeConfig.cron.fields.weekday'), placeholder: '*', hint: t('logic.nodeConfig.cron.fields.weekdayHint') },
])

function parseCronToFields(expr) {
  const parts = (expr || '0 7 * * *').trim().split(/\s+/)
  if (parts.length === 5) parts.unshift('')
  if (parts.length === 6) parts.forEach((part, index) => { cronFields.value[index].value = part })
}

function cronFieldsToExpr() {
  const [second, ...rest] = cronFields.value.map(f => f.value.trim())
  const fields = rest.map(value => value || '*')
  return (second ? [second, ...fields] : fields).join(' ')
}

// ── Cron check against the backend's OBS cron dialect (#1567) ─────────────
const CRON_CHECK_DELAY_MS = 300
const cronCheck = ref(null)
let cronCheckTimer = null
let cronCheckSeq = 0

async function checkCron(expr) {
  const seq = ++cronCheckSeq
  try {
    const { data } = await logicApi.validateCron(expr)
    if (seq === cronCheckSeq) cronCheck.value = data
  } catch {
    if (seq === cronCheckSeq) cronCheck.value = null
  }
}

function scheduleCronCheck() {
  clearTimeout(cronCheckTimer)
  // Drop the result and any answer still on its way: both belong to the old text.
  cronCheckSeq++
  cronCheck.value = null
  if (!isCronNode.value) return
  // Like the scheduler: the default only for a node without the setting, an
  // emptied field is checked as it is.
  const cron = localData.value.cron
  const expr = cron === undefined ? '0 7 * * *' : String(cron).trim()
  cronCheckTimer = setTimeout(() => checkCron(expr), CRON_CHECK_DELAY_MS)
}

// Rendered only for an invalid answer, which always carries an error.
// croniter 6.2 rejected this text before the cron dialect (#1567): the block is not
// scheduled while its expression is still that text (obs/logic/cron_migration.py).
const cronRejected = computed(() => localData.value.cron_rejected != null && localData.value.cron === localData.value.cron_rejected)

const cronErrorText = computed(() => {
  const error = cronCheck.value.error
  const key = `logic.nodeConfig.cron.errors.${error.code}`
  const field = error.field ? t(`logic.nodeConfig.cron.fieldNames.${error.field}`) : ''
  return te(key) ? t(key, { field, token: error.token ?? '' }) : error.message
})

function cronRunText(run, runs) {
  // The backend sends the run in the system timezone: show its wall clock.
  const wallClock = run.slice(0, 19)
  const text = wallClock.replace('T', ' ')
  // When clocks go back, one wall clock time occurs twice: the UTC offset tells them apart.
  const repeated = runs.some(other => other !== run && other.slice(0, 19) === wallClock)
  return repeated ? `${text} (UTC${run.slice(19)})` : text
}

function onCronFieldChange() {
  localData.value.cron = cronFieldsToExpr()
  emitUpdate()
}

function onCronExprChange() {
  parseCronToFields(localData.value.cron)
  emitUpdate()
}

const cronPresetValue = computed(() => {
  const expr = (localData.value.cron || '').trim()
  return ALL_CRON_PRESETS.value.find(p => p.expr === expr)?.expr ?? ''
})

function onCronPresetChange(e) {
  const expr = e.target.value
  if (expr) {
    localData.value.cron = expr
    parseCronToFields(expr)
    emitUpdate()
  }
}

const cronDescription = computed(() => {
  const expr = (localData.value.cron || '').trim()
  return ALL_CRON_PRESETS.value.find(p => p.expr === expr)?.label ?? ''
})

// ── Computed ───────────────────────────────────────────────────────────────
const nodeDef = computed(() => props.nodeTypes.find(nt => nt.type === props.node?.type))

const isDatapointNode = computed(() =>
  props.node?.type === 'datapoint_read' || props.node?.type === 'datapoint_write'
)
const isWrite          = computed(() => props.node?.type === 'datapoint_write')
const isCronNode       = computed(() => props.node?.type === 'timer_cron')
const isMathFormulaNode = computed(() => props.node?.type === 'math_formula')
const isMathRulesNode  = computed(() => props.node?.type === 'math_rules')
const isApiClientNode  = computed(() => props.node?.type === 'api_client')
const isExtractorNode  = computed(() =>
  props.node?.type === 'json_extractor' || props.node?.type === 'xml_extractor'
)
const isSubstringExtractorNode = computed(() => props.node?.type === 'substring_extractor')
const isStringConcatNode = computed(() => props.node?.type === 'string_concat')
const isStringReplaceNode = computed(() => props.node?.type === 'string_replace')
const isSensorWatchdogNode = computed(() => props.node?.type === 'sensor_watchdog')
const isHemsSurplusNode = computed(() => props.node?.type === 'hems_surplus')
const isICalNode          = computed(() => props.node?.type === 'ical')
const isWakeOnLanNode     = computed(() => props.node?.type === 'wake_on_lan')
const isHostCheckNode     = computed(() => props.node?.type === 'host_check')
// Nodes saved before issue #1274 carry no trigger_mode and keep the rising-edge
// behaviour on the backend — show exactly that instead of the schema default.
const triggerModeValue    = computed(() => (localData.value.trigger_mode === 'event' ? 'event' : 'edge'))
function onTriggerModeChange(event) {
  localData.value.trigger_mode = event.target.value
  emitUpdate()
}
const isMessageArchiveNode = computed(() => props.node?.type === 'message_archive')
const isNotifyMessageNode = computed(() => props.node?.type === 'notify_message')
const selectedMessageAdapter = computed(() => messageAdapters.value.find(instance => instance.id === localData.value.adapter_instance_id))
function notificationProviderEnabled(config) {
  if (config?.enabled === true || config?.enabled === 1) return true
  if (typeof config?.enabled === 'string') {
    return ['true', '1', 'yes', 'on'].includes(config.enabled.trim().toLowerCase())
  }
  return false
}
const notificationTargets = computed(() => {
  const providers = selectedMessageAdapter.value?.config?.providers || {}
  return Object.entries(providers).flatMap(([provider, config]) => notificationProviderEnabled(config)
    ? Object.keys(config.targets || {}).map(target => ({ provider, target, key: `${provider}/${target}` }))
    : [])
})
const isDecisionNode      = computed(() => props.node?.type === 'decision')
const isValueMappingNode  = computed(() => props.node?.type === 'value_mapping')
const isValueSequenceNode = computed(() => props.node?.type === 'value_sequence')
const isCommentNode       = computed(() => props.node?.type === 'comment')
const sequenceSteps = computed(() => Array.isArray(localData.value.steps) ? localData.value.steps : [])
const selectedMessageArchiveMissing = computed(() => {
  const id = localData.value.archive_id
  return !!id && !messageArchives.value.some((archive) => archive.id === id)
})

const MAC_RE = /^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$/
const macAddressError = computed(() => {
  const mac = (localData.value.mac_address || '').trim()
  if (!mac) return ''
  return MAC_RE.test(mac) ? '' : t('logic.nodeConfig.wake_on_lan.invalidMac')
})

const IPV4_RE = /^(25[0-5]|2[0-4]\d|1\d{2}|[1-9]?\d)\.(25[0-5]|2[0-4]\d|1\d{2}|[1-9]?\d)\.(25[0-5]|2[0-4]\d|1\d{2}|[1-9]?\d)\.(25[0-5]|2[0-4]\d|1\d{2}|[1-9]?\d)$/
const broadcastIpError = computed(() => {
  const ip = (localData.value.broadcast_ip || '').trim()
  if (!ip) return ''
  return IPV4_RE.test(ip) ? '' : t('logic.nodeConfig.wake_on_lan.invalidBroadcastIp')
})

const portError = computed(() => {
  const p = localData.value.port
  if (p === '' || p === null || p === undefined) return ''
  const n = Number(p)
  if (!Number.isInteger(n) || n < 1 || n > 65535) return t('logic.nodeConfig.wake_on_lan.invalidPort')
  return ''
})

// ── iCal: filter management ───────────────────────────────────────────────
const icalFilters = computed(() => {
  try {
    const parsed = JSON.parse(localData.value.filters || '[]')
    return Array.isArray(parsed) ? parsed : []
  } catch { return [] }
})

function _icalSave(filters) {
  localData.value.filters = JSON.stringify(filters)
  localData.value.filter_count = filters.length
  emitUpdate()
}

function icalAddFilter() {
  const filters = icalFilters.value.slice()
  filters.push({
    name: t('logic.nodeConfig.ical.filterN', { n: filters.length + 1 }),
    field_logic: 'or',
    summary_pattern: '',
    location_pattern: '',
    description_pattern: '',
    case_sensitive: false,
  })
  _icalSave(filters)
}

function icalRemoveFilter(i) {
  const filters = icalFilters.value.slice()
  filters.splice(i, 1)
  _icalSave(filters)
}

function icalUpdateFilter(i, key, value) {
  const filters = icalFilters.value.map(f => ({ ...f }))
  filters[i][key] = value
  _icalSave(filters)
}

// ── string_concat: dynamic slot count ─────────────────────────────────────
const concatCount = computed(() => Math.max(2, Math.min(20, Number(localData.value.count) || 2)))
const concatSlots = computed(() => Array.from({ length: concatCount.value }, (_, i) => i + 1))

function onConcatCountChange(e) {
  const v = Math.max(2, Math.min(20, parseInt(e.target.value) || 2))
  localData.value.count = v
  emitUpdate()
}

// ── Decision / value_mapping: shared condition row management ─────────────
function _parseRows(raw) {
  if (Array.isArray(raw)) {
    return raw.filter(row => row && typeof row === 'object' && !Array.isArray(row))
  }
  if (typeof raw !== 'string') return []
  try {
    const parsed = JSON.parse(raw || '[]')
    return Array.isArray(parsed)
      ? parsed.filter(row => row && typeof row === 'object' && !Array.isArray(row))
      : []
  } catch { return [] }
}

function _defaultDecisionRows() {
  return [
    { handle: 'out_1', operator: 'eq' },
    { handle: 'out_2', operator: 'eq' },
  ]
}

function _defaultMappingRows() {
  return [
    { operator: 'eq', result: '' },
    { operator: 'eq', result: '' },
  ]
}

const decisionConditions = computed(() => {
  const rows = _parseRows(localData.value.conditions)
  return rows.length ? rows : _defaultDecisionRows()
})

const mappingRules = computed(() => {
  const rows = _parseRows(localData.value.rules)
  return rows.length ? rows : _defaultMappingRows()
})

const conditionRows = computed(() =>
  isDecisionNode.value ? decisionConditions.value : mappingRules.value
)

function conditionRowName(row, i) {
  if (row.name) return row.name
  return isDecisionNode.value
    ? t('logic.nodeConfig.decision.defaultOutput', { n: i + 1 })
    : t('logic.nodeConfig.mapping.defaultRule', { n: i + 1 })
}

function _saveConditionRows(rows) {
  if (isDecisionNode.value) {
    localData.value.conditions = JSON.stringify(rows.map((row, i) => ({
      ...row,
      handle: row.handle || `out_${i + 1}`,
    })).map(row => {
      if (!row.name) delete row.name
      return row
    }))
  } else {
    localData.value.rules = JSON.stringify(rows.map(row => {
      const next = { ...row }
      if (!next.name) delete next.name
      return next
    }))
  }
  emitUpdate()
}

function addDecisionCondition() {
  const rows = decisionConditions.value.map(r => ({ ...r }))
  const nextNumber = rows.reduce((max, row) => {
    const match = String(row.handle || '').match(/^out_(\d+)$/)
    return match ? Math.max(max, Number(match[1])) : max
  }, 0) + 1
  rows.push({
    handle: `out_${nextNumber}`,
    operator: 'eq',
  })
  _saveConditionRows(rows)
}

function addMappingRule() {
  const rows = mappingRules.value.map(r => ({ ...r }))
  rows.push({
    operator: 'eq',
    result: '',
  })
  _saveConditionRows(rows)
}

function updateConditionRow(i, key, value) {
  const rows = conditionRows.value.map(r => ({ ...r }))
  if (!rows[i]) return
  rows[i][key] = value
  if (key === 'operator' && value !== 'range') {
    delete rows[i].min
    delete rows[i].max
    delete rows[i].value_to
  }
  _saveConditionRows(rows)
}

function removeConditionRow(i) {
  const rows = conditionRows.value.map(r => ({ ...r }))
  if (rows.length <= 2) return
  rows.splice(i, 1)
  _saveConditionRows(rows)
}

function isTextCondition(operator) {
  return ['text_eq', 'contains', 'starts_with', 'ends_with', 'regex'].includes(operator)
}

// ── string_replace: ordered search/replace rules (issue #871) ─────────────
// Rules are persisted as a JSON string (like decision/value_mapping) so the
// list stays one config field; order is meaningful — each rule works on the
// result of its predecessor.
function _defaultReplaceRule() {
  return { search: '', replace: '', mode: 'plain', case_sensitive: true, replace_all: true }
}

const stringReplaceRules = computed(() => {
  const rows = _parseRows(localData.value.rules)
  return rows.length ? rows : [_defaultReplaceRule()]
})

// Same normalisation as the executor: anything that is not "regex" (after
// trimming and lowercasing) is a plain search, so a rule imported as "REGEX"
// is not shown as a plain one while being executed as a regular expression.
function replaceRuleIsRegex(rule) {
  return String(rule.mode ?? '').trim().toLowerCase() === 'regex'
}

// Mirrors GraphExecutor._to_bool for the two rule flags that default to true.
// A checkbox bound to `value !== false` would show "on" for an imported rule
// carrying null, 0, "false" or "off" — all of which the executor reads as off.
const FALSY_RULE_FLAGS = ['0', 'false', 'no', 'off', '']

function replaceRuleFlag(rule, key) {
  const value = rule[key]
  if (value === undefined) return true
  if (typeof value === 'string') return !FALSY_RULE_FLAGS.includes(value.trim().toLowerCase())
  return Boolean(value)
}

function _cloneReplaceRules() {
  return stringReplaceRules.value.map(rule => ({ ...rule }))
}

function _saveReplaceRules(rows) {
  localData.value.rules = JSON.stringify(rows)
  emitUpdate()
}

function addReplaceRule() {
  _saveReplaceRules([..._cloneReplaceRules(), _defaultReplaceRule()])
}

function updateReplaceRule(i, key, value) {
  const rows = _cloneReplaceRules()
  if (!rows[i]) return
  rows[i][key] = value
  _saveReplaceRules(rows)
}

function removeReplaceRule(i) {
  const rows = _cloneReplaceRules()
  if (rows.length <= 1 || !rows[i]) return
  rows.splice(i, 1)
  _saveReplaceRules(rows)
}

function moveReplaceRule(i, delta) {
  const rows = _cloneReplaceRules()
  const target = i + delta
  if (target < 0 || target >= rows.length) return
  ;[rows[i], rows[target]] = [rows[target], rows[i]]
  _saveReplaceRules(rows)
}

// ── hems_surplus / math_rules: the editor component hands back the complete data object ──
function onBlockEditorUpdate(next) {
  localData.value = { ...next }
  emitUpdate()
}

// ── sensor_watchdog: per-input timeout/fault-value rows (issue #1218) ─────
// Own dedicated array field ("inputs"), same JSON-string persistence and
// row-editing shape as string_replace's "rules" above — kept separate
// rather than folded into it because the row schema (label/timeout_s/
// fault_value) and the 1-input floor (vs. string_replace's 1) are unrelated
// to search/replace's own fields.
function _defaultWatchdogInput() {
  return { label: '', timeout_s: 60, fault_value: null, repeat_s: 0 }
}

const watchdogInputs = computed(() => {
  const rows = _parseRows(localData.value.inputs)
  return rows.length ? rows : [_defaultWatchdogInput()]
})

function _cloneWatchdogInputs() {
  return watchdogInputs.value.map(row => ({ ...row }))
}

function _saveWatchdogInputs(rows) {
  localData.value.inputs = JSON.stringify(rows)
  emitUpdate()
}

function addWatchdogInput() {
  const rows = _cloneWatchdogInputs()
  if (rows.length >= 10) return
  rows.push(_defaultWatchdogInput())
  _saveWatchdogInputs(rows)
}

function updateWatchdogInput(i, key, value) {
  const rows = _cloneWatchdogInputs()
  if (!rows[i]) return
  rows[i][key] = key === 'timeout_s' || key === 'repeat_s' ? Number(value) : value
  _saveWatchdogInputs(rows)
}

function removeWatchdogInput(i) {
  const rows = _cloneWatchdogInputs()
  if (rows.length <= 1 || !rows[i]) return
  rows.splice(i, 1)
  _saveWatchdogInputs(rows)
}

// ── Extractor: preview + path helpers ─────────────────────────────────────
const activeExtractorRow = ref(null)

// Debug tab lists extractor outputs under their configured names (issue #1104)
const debugOutputLabels = computed(() => ({ ...extractorOutputLabels(props.node, t), ...hemsOutputLabels(props.node, t) }))

const extractorPreview = computed(() => {
  if (!props.node) return ''
  return props.nodeOutputs[props.node.id]?._preview ?? ''
})

// Collect XPath expressions from XML — simple .//tag plus positional .//tag[n]/child paths
function _collectXmlPaths(rootEl) {
  const paths = new Set()

  // Collect descendant paths anchored below a positional base (e.g. .//book[1])
  function collectBelow(el, basePath, depth) {
    if (depth > 5) return
    for (const child of Array.from(el.children)) {
      const tag = child.tagName
      const siblings = Array.from(el.children).filter(c => c.tagName === tag)
      const seg = siblings.length > 1 ? `${tag}[${siblings.indexOf(child) + 1}]` : tag
      const p = `${basePath}/${seg}`
      paths.add(p)
      collectBelow(child, p, depth + 1)
    }
  }

  function walk(el, depth) {
    if (depth > 8) return
    const tag = el.tagName
    paths.add(`.//${tag}`)

    // Attribute-based discriminators
    for (const attr of Array.from(el.attributes || [])) {
      paths.add(`.//${tag}[@${attr.name}="${attr.value}"]`)
    }

    // Positional path when there are multiple siblings with same tag
    const parent = el.parentElement
    if (parent) {
      const siblings = Array.from(parent.children).filter(c => c.tagName === tag)
      if (siblings.length > 1) {
        const idx = siblings.indexOf(el) + 1
        const base = `.//` + tag + `[${idx}]`
        paths.add(base)
        collectBelow(el, base, 1)
      }
    }

    for (const child of Array.from(el.children)) {
      walk(child, depth + 1)
    }
  }

  walk(rootEl, 0)
  return [...paths]
}

// Parsed once per received payload — the path list and every output row's
// live preview read from this instead of re-parsing the (up to 256 KB)
// snapshot on each render.
const extractorParsedJson = computed(() => {
  const preview = extractorPreview.value
  if (!preview || props.node?.type !== 'json_extractor') return undefined
  try { return parseExtractorJson(preview) } catch { return undefined }
})

// The backend pruned the snapshot (arrays/strings shortened) because the
// document exceeded its size limit — row previews may then differ from the
// block's real outputs.
const extractorPreviewPruned = computed(() =>
  !!props.node && props.nodeOutputs[props.node.id]?._preview_pruned === true
)

// JSON path scan — bounded; `truncated` drives the hint below the picker.
const extractorJsonPathScan = computed(() => {
  const obj = extractorParsedJson.value
  return obj === undefined ? { paths: [], truncated: false } : collectJsonPaths(obj, EXTRACTOR_MAX_PATHS)
})
const extractorPathsTruncated = computed(() => extractorJsonPathScan.value.truncated)

const extractorPaths = computed(() => {
  const preview = extractorPreview.value
  if (!preview) return []
  if (props.node?.type === 'json_extractor') {
    return extractorJsonPathScan.value.paths
  } else {
    try {
      const doc = new DOMParser().parseFromString(preview, 'text/xml')
      if (doc.querySelector('parsererror')) return []
      return _collectXmlPaths(doc.documentElement)
    } catch { return [] }
  }
})

// ── JSON Extractor: multi-path management ─────────────────────────────────
const jsonPaths = computed(() => {
  if (props.node?.type !== 'json_extractor') return []
  try {
    const parsed = JSON.parse(localData.value.json_paths || '[]')
    return Array.isArray(parsed) ? parsed : []
  } catch { return [] }
})

function _saveJsonPaths(paths) {
  localData.value.json_paths = JSON.stringify(paths)
  emitUpdate()
}

function addJsonPath() {
  const paths = jsonPaths.value.slice()
  paths.push({ label: t('logic.nodeConfig.extractor.valueN', { n: paths.length + 1 }), path: '' })
  _saveJsonPaths(paths)
  activeExtractorRow.value = paths.length - 1
}

function removeJsonPath(i) {
  const paths = jsonPaths.value.slice()
  paths.splice(i, 1)
  _saveJsonPaths(paths)
  activeExtractorRow.value = paths.length > 0 ? Math.min(i, paths.length - 1) : null
}

function updateJsonPath(i, key, value) {
  const paths = jsonPaths.value.map(p => ({ ...p }))
  paths[i][key] = value
  _saveJsonPaths(paths)
}

// ── Extractor variables (issue #1301) ─────────────────────────────────────
const blockObsSlots = computed(() => configuredObsSlots(localData.value.variables))
const extractorObsSlots = blockObsSlots
// Issues belong to the configuration of the run that reported them: hidden once it was edited.
const configSignature = computed(() => JSON.stringify(localData.value))
const issuesRunSignature = ref('')
watch(
  [() => props.node?.id, () => (props.node ? props.nodeOutputs?.[props.node.id] : null)],
  () => { issuesRunSignature.value = configSignature.value },
  { flush: 'post' },
)
onMounted(() => { issuesRunSignature.value = configSignature.value })
const extractorIssues = computed(() => {
  const issues = props.node ? props.nodeOutputs?.[props.node.id]?._issues : null
  return Array.isArray(issues) && issuesRunSignature.value === configSignature.value ? issues : []
})

// Append a variable token to a plain text field of the block (#1301).
function appendVariable(key, token) {
  localData.value[key] = `${localData.value[key] || ''}${token}`
  emitUpdate()
}

// Server-reported variable issues of the block's last run (concat/replace).
const blockIssues = extractorIssues

// Server-resolved path of output row i (empty until the block ran with variables).
// Ignored once the path or an object binding was edited after that run.
const bindingSignature = computed(() => JSON.stringify(normaliseObjectVariables(localData.value.variables).map(v => v.datapoint_id)))
const resolvedRunSignature = ref('')
watch(
  [() => props.node?.id, () => (props.node ? props.nodeOutputs?.[props.node.id] : null)], // compared per element: a parent re-sync of the node object must not count
  () => { resolvedRunSignature.value = bindingSignature.value },
  { flush: 'post' }, // after the node watcher refilled localData
)
onMounted(() => { resolvedRunSignature.value = bindingSignature.value })

function extractorResolvedPath(i) {
  const out = props.node ? props.nodeOutputs?.[props.node.id] : null
  const resolved = out?._resolved_paths
  if (!Array.isArray(resolved) || typeof resolved[i] !== 'string') return ''
  if (resolvedRunSignature.value !== bindingSignature.value) return ''
  const rows = props.node?.type === 'xml_extractor' ? xmlPaths.value : jsonPaths.value
  const current = String(rows[i]?.path ?? '').trim()
  return out._path_templates?.[i] === current ? resolved[i] : ''
}

function insertExtractorVariable(kind, i, token) {
  const isJson = kind === 'json'
  const entry = (isJson ? jsonPaths.value : xmlPaths.value)[i]
  if (!entry) return
  ;(isJson ? updateJsonPath : updateXmlPath)(i, 'path', `${entry.path || ''}${token}`)
}

function jsonPathPreview(i) {
  const obj = extractorParsedJson.value
  if (obj === undefined) return null
  const entry = jsonPaths.value[i]
  if (!entry?.path) return null
  try {
    const normPath = (extractorResolvedPath(i) || entry.path).replace(/\[(\d+)\]/g, '.$1')
    const parts = normPath.split('.').filter(Boolean)
    let cur = obj
    for (const p of parts) {
      if (cur === null || typeof cur !== 'object') return null
      cur = Array.isArray(cur) ? cur[Number(p)] : cur[p]
    }
    return cur !== undefined ? cur : null
  } catch { return null }
}

function migrateJsonToMultiPath() {
  const legacyPath = (localData.value.json_path || '').trim()
  if (!legacyPath) return
  localData.value.json_paths = JSON.stringify([{ label: t('logic.nodeConfig.extractor.valueN', { n: 1 }), path: legacyPath }])
  localData.value.json_path = ''
  emitUpdate()
}

// ── XML Extractor: multi-path management ──────────────────────────────────
const xmlPaths = computed(() => {
  if (props.node?.type !== 'xml_extractor') return []
  try {
    const parsed = JSON.parse(localData.value.xml_paths || '[]')
    return Array.isArray(parsed) ? parsed : []
  } catch { return [] }
})

function _saveXmlPaths(paths) {
  localData.value.xml_paths = JSON.stringify(paths)
  emitUpdate()
}

function addXmlPath() {
  const paths = xmlPaths.value.slice()
  paths.push({ label: t('logic.nodeConfig.extractor.valueN', { n: paths.length + 1 }), path: '' })
  _saveXmlPaths(paths)
  activeExtractorRow.value = paths.length - 1
}

function removeXmlPath(i) {
  const paths = xmlPaths.value.slice()
  paths.splice(i, 1)
  _saveXmlPaths(paths)
  activeExtractorRow.value = paths.length > 0 ? Math.min(i, paths.length - 1) : null
}

function updateXmlPath(i, key, value) {
  const paths = xmlPaths.value.map(p => ({ ...p }))
  paths[i][key] = value
  _saveXmlPaths(paths)
}

function xmlPathPreview(i) {
  const preview = extractorPreview.value
  if (!preview) return null
  const entry = xmlPaths.value[i]
  if (!entry?.path) return null
  try {
    const doc = new DOMParser().parseFromString(preview, 'text/xml')
    if (doc.querySelector('parsererror')) return null
    const el = doc.evaluate(extractorResolvedPath(i) || entry.path, doc, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue
    return el ? el.textContent?.trim() ?? null : null
  } catch { return null }
}

function migrateXmlToMultiPath() {
  const legacyPath = (localData.value.xml_path || '').trim()
  if (!legacyPath) return
  localData.value.xml_paths = JSON.stringify([{ label: t('logic.nodeConfig.extractor.valueN', { n: 1 }), path: legacyPath }])
  localData.value.xml_path = ''
  emitUpdate()
}

// ── Substring / RegEx extractor ───────────────────────────────────────────
const substrTestInput = ref('')

// Use typed test input if present, otherwise fall back to received preview
const _substrSource = computed(() => substrTestInput.value || extractorPreview.value || '')

const substrTestResult = computed(() => {
  const text = _substrSource.value
  if (!text) return null
  const mode = localData.value.mode || 'rechts_von'
  try {
    if (mode === 'links_von' || mode === 'rechts_von') {
      const search = localData.value.search || ''
      if (!search) return null
      const occ = localData.value.occurrence || 'first'
      const idx = occ === 'last' ? text.lastIndexOf(search) : text.indexOf(search)
      if (idx === -1) return null
      return mode === 'links_von' ? text.slice(0, idx) : text.slice(idx + search.length)
    }
    if (mode === 'zwischen') {
      const sm = localData.value.start_marker || ''
      const em = localData.value.end_marker   || ''
      if (!sm || !em) return null
      const is = text.indexOf(sm)
      if (is === -1) return null
      const afterS = is + sm.length
      const ie = text.indexOf(em, afterS)
      return ie === -1 ? null : text.slice(afterS, ie)
    }
    if (mode === 'ausschneiden') {
      const start  = Number(localData.value.start  ?? 0)
      const length = Number(localData.value.length ?? -1)
      return length < 0 ? text.slice(start) : text.slice(start, start + length)
    }
    if (mode === 'regex') {
      const pattern = localData.value.pattern || ''
      if (!pattern) return null
      const flagStr = (localData.value.flags || '').toLowerCase().replace(/[^ims]/g, '')
      const re = new RegExp(pattern, flagStr)
      const m  = text.match(re)
      if (!m) return null
      const group = Number(localData.value.group ?? 0)
      return m[group] !== undefined ? m[group] : null
    }
  } catch { return null }
  return null
})

const substringRegex101Url = computed(() => {
  const pattern = localData.value.pattern || ''
  const flags   = (localData.value.flags   || '').toLowerCase().replace(/[^ims]/g, '')
  const test    = _substrSource.value.slice(0, 2000)
  const params  = new URLSearchParams({ regex: pattern, flags, testString: test })
  return `https://regex101.com/?${params.toString()}`
})

// Every schema field the generic form owns. Keeps carrying fields that are
// currently hidden, so they are still maintained when a sibling changes.
const schemaFields = computed(() => {
  const schema = nodeDef.value?.config_schema ?? {}
  return Object.fromEntries(
    Object.entries(schema).filter(([k]) => !k.startsWith('datapoint_'))
  )
})

// The subset actually rendered right now.
const configFields = computed(() =>
  Object.fromEntries(Object.entries(schemaFields.value).filter(([, schema]) => isFieldVisible(schema)))
)

// A field may declare `visible_when: { field, not_in }` to hide itself while
// another field makes it meaningless — e.g. an edge value while that direction
// only pulses its trigger. An exclusion rather than an exact match, so a
// setting the runtime still treats as value-sending (imported, or added later)
// keeps its field visible. Resolved through configuredValue, so a node saved
// before the referenced field existed takes its schema default while an
// explicit null stays null — which the runtime also treats as "not one of the
// excluded settings" and therefore as value-sending.
function isFieldVisible(schema) {
  const rule = schema?.visible_when
  if (!rule) return true
  const current = configuredValue(rule.field, schemaFields.value[rule.field])
  return !rule.not_in.includes(current)
}

const formulaPreset = computed({
  get() {
    const f = localData.value.value_formula || ''
    if (!f) return ''
    return ALL_PRESETS.value.find(p => p.f === f)?.f ?? '__custom__'
  },
  set(v) { void v },
})

const outputFormulaPreset = computed(() => {
  const f = localData.value.output_formula || ''
  if (!f) return ''
  return ALL_PRESETS.value.find(p => p.f === f)?.f ?? '__custom__'
})

const hasTransform = computed(() =>
  !!(localData.value.value_formula || '').trim() || !!valueMapPreset.value
)
const hasFilter    = computed(() => {
  const d = localData.value
  return boolVal('trigger_on_change') || boolVal('only_on_change') ||
         !!(d.min_delta || d.min_delta_pct || d.throttle_value)
})

// One tab bar per block: the setting tabs a block already has (DataPoint
// blocks) or a single "Settings" tab, plus the debug values while debug mode
// is on. Blocks without setting tabs therefore show a bar only in debug mode.
const panelTabs = computed(() => {
  const settingsTabs = isDatapointNode.value
    ? tabs.value.map(tab => ({ ...tab, debug: false }))
    : [{ id: 'settings', label: t('logic.nodeConfig.panelTabs.settings'), dot: false, debug: false }]
  if (!props.debugMode) return settingsTabs
  return [...settingsTabs, { id: 'debug', label: t('logic.nodeConfig.panelTabs.debug'), dot: false, debug: true }]
})

function selectPanelTab(tab) {
  panelTab.value = tab.debug ? 'debug' : 'settings'
  if (!tab.debug && isDatapointNode.value) activeTab.value = tab.id
}

function isPanelTabActive(tab) {
  if (tab.debug) return panelTab.value === 'debug'
  if (panelTab.value === 'debug') return false
  return !isDatapointNode.value || activeTab.value === tab.id
}

watch(() => props.debugMode, isDebugMode => { panelTab.value = isDebugMode ? 'debug' : 'settings' })

const tabs = computed(() => [
  { id: 'connection', label: t('logic.nodeConfig.tabs.connection'), dot: false              },
  { id: 'transform',  label: t('logic.nodeConfig.tabs.transform'),  dot: hasTransform.value },
  { id: 'filter',     label: t('logic.nodeConfig.tabs.filter'),     dot: hasFilter.value    },
])

// ── Helpers ────────────────────────────────────────────────────────────────
function boolVal(key) {
  const v = localData.value[key]
  return v === true || v === 'true'
}
function setBool(key, val) {
  localData.value[key] = val
}

function nodeDescription(def) {
  if (!def?.type) return def?.description ?? ''
  const key = `logic.nodeDescriptions.${def.type}`
  return te(key) ? t(key) : (def.description ?? '')
}

// Enum options are stored as stable identifiers ("both", "bool", ...). Render
// them through logic.nodeConfig.<type>.<field>Options.<value> so the editor
// does not show raw English in a localized UI; the identifier itself remains
// the fallback for schemas that declare no translations.
function enumOptionLabel(nodeType, fieldKey, option) {
  const key = `logic.nodeConfig.${nodeType}.${fieldKey}Options.${option}`
  return te(key) ? t(key) : option
}

// A schema field may declare `value_type_field`, naming the sibling field that
// decides how it is entered — a true/false dropdown, a number input, or plain
// text. Returns '' when the field has no such dependency.
function typedValueKind(schema) {
  if (!schema?.value_type_field) return ''
  // Mirrors node.data.get("data_type", <schema default>): only an ABSENT key
  // takes the default. An explicit null is a configured type that
  // _coerce_typed_value does not recognise, and it then returns the value
  // uncoerced — so fall through to the plain text field rather than guessing
  // a type and misstating what runs.
  return (configuredValue(schema.value_type_field, schemaFields.value[schema.value_type_field]) ?? '')
}

// Boolean fields the backend reads by IDENTITY against False rather than by
// truthiness. LogicManager excludes a node from the persisted snapshot only
// for `n.data.get("persist_state") is False`, so an imported 0, "" or [] still
// has its state saved and restored — rendering those as unchecked would state
// the opposite of what runs. The field name is the key because that single
// check covers every block type that declares the setting.
const IDENTITY_FALSE_BOOLEAN_FIELDS = new Set(['persist_state'])

// Whether a boolean schema field renders as checked. An explicit null is not
// a boolean, and every backend consumer of these fields falls back to its own
// default behaviour for one: LogicManager opts a node out of persistence only
// for a literal False, the Gate tests negate_enable for truthiness, and the
// API client passes verify_ssl to requests, which treats None as its default.
// In each case that lands on the field's declared default, so show it.
//
// Known limit: for a configured value that is neither a boolean nor null —
// 0, "", [] — the remaining consumers genuinely disagree, and a generic form
// cannot encode per-field semantics beyond the identity list above. Those
// consumers all read the raw value with Python's own truthiness (`if
// d.get(...)`), which is what isPythonTruthy mirrors — `!!value` would call an
// imported empty list or object enabled where the backend reads it as false.
function schemaBooleanChecked(key, schema) {
  const value = configuredValue(key, schema)
  if (value === null || value === undefined) return !!(schema?.default ?? false)
  if (IDENTITY_FALSE_BOOLEAN_FIELDS.has(key)) return value !== false
  return isPythonTruthy(value)
}

// The value the enum dropdown shows: '' whenever the configured setting is
// not one the schema lists, so the blank placeholder is selected rather than
// the first real option.
function enumDisplayValue(key, schema) {
  const value = configuredValue(key, schema)
  return schema?.enum?.includes(value) ? value : ''
}

// The backend reads a configured field as d.get(key, <schema default>), so an
// absent key takes the default while an explicit null stays null and is
// handled by the coercion itself. `??` cannot express that difference.
function configuredValue(key, schema) {
  return key in localData.value ? localData.value[key] : schema?.default
}

// Switching that sibling leaves the dependent values in the previous notation
// ("true" once Number is selected). Re-normalize them so the widget always has
// something valid to show and the backend never receives a stale notation.
function onSchemaEnumChange(key, event) {
  // Bound with :value rather than v-model so a missing field can render the
  // schema default; that also means the pick has to be written here.
  localData.value[key] = event.target.value
  // Deliberately schemaFields, not configFields: a dependent value that is
  // hidden right now must still be normalized, or it would resurface in the
  // previous notation once its direction is switched back on.
  for (const [fieldKey, fieldSchema] of Object.entries(schemaFields.value)) {
    if (fieldSchema?.value_type_field !== key) continue
    localData.value[fieldKey] = normaliseTypedValue(configuredValue(fieldKey, fieldSchema), localData.value[key])
  }
  emitUpdate()
}

// A directly entered value goes through the same rule as a type switch —
// otherwise "1e309" is stored as JavaScript Infinity, which serializes to null.
// Bound through normaliseTypedValue rather than v-model: an imported node may
// carry a backend-supported spelling such as "False" or "off", which matches
// neither option value and would leave the dropdown blank. Display is
// normalized; the stored value is only rewritten once the user picks one.
function onBooleanFieldChange(key, event) {
  localData.value[key] = event.target.value
  emitUpdate()
}

// Reads the DOM value, not localData: the input is bound through
// normaliseTypedValue rather than v-model, so localData still holds the
// pre-edit value at this point.
// Same reason as onSchemaEnumChange: the checkbox renders the schema default
// when the field is absent, so v-model cannot own the value.
function onSchemaBooleanChange(key, event) {
  localData.value[key] = event.target.checked
  emitUpdate()
}

function onTypedValueChange(key, schema, event) {
  localData.value[key] = normaliseTypedValue(event.target.value, typedValueKind(schema))
  emitUpdate()
}

// Delegates to the shared rule so the panel and the block card cannot drift
// apart; the caller resolves the configured value first (see configuredValue),
// because only an ABSENT field takes the schema default at the backend.
function normaliseTypedValue(value, kind) {
  return coercedValueText(value, kind)
}

function fieldLabel(nodeType, fieldKey, fallback) {
  const key = `logic.nodeConfig.${nodeType}.${fieldKey}`
  return te(key) ? t(key) : (fallback ?? fieldKey)
}

// ── Watchers ───────────────────────────────────────────────────────────────
watch(() => props.node, (n) => {
  if (n) {
    localData.value = { ...n.data }
    dpSearch.value  = n.data.datapoint_name || ''
    dpResults.value = []
    activeTab.value = 'connection'
    activeExtractorRow.value = null
    urlTargetDecision.value = null
    urlTargetMsg.value = null
    if (n.type === 'timer_cron') {
      parseCronToFields(n.data.cron || '0 7 * * *')
    }
    if (n.type === 'api_client' && !localData.value.auth_type) {
      localData.value.auth_type = 'none'
    }
    if (n.type === 'ical') {
      localData.value.max_payload_size_mb = normaliseIcalPayloadSize(localData.value.max_payload_size_mb)
    }
    if (VARIABLE_BLOCK_TYPES.includes(n.type)) {
      localData.value.variables = normaliseObjectVariables(localData.value.variables)
    }
    if (n.type === 'message_archive') {
      if (!localData.value.type) localData.value.type = 'automation'
      if (!localData.value.severity) localData.value.severity = 'info'
      if (localData.value.archive_id) localData.value.archive_id = String(localData.value.archive_id).toLowerCase()
      loadMessageArchives()
    }
    if (n.type === 'notify_message') loadMessageAdapters()
    if (n.type === 'value_sequence') {
      if (sequenceSearchNodeId.value !== n.id) {
        sequenceSearchNodeId.value = n.id
        sequenceSearchDrafts.value = []
      }
      let steps = n.data.steps
      if (typeof steps === 'string') {
        try { steps = JSON.parse(steps) } catch { steps = [] }
      }
      localData.value.steps = Array.isArray(steps) ? steps.filter(step => step && typeof step === 'object' && !Array.isArray(step)) : []
      sequenceSearches.value = localData.value.steps.map((step, index) => step.datapoint_name || sequenceSearchDrafts.value[index] || '')
      sequenceDpResults.value = localData.value.steps.map(() => [])
    }
    if (n.type === 'datapoint_read' || n.type === 'datapoint_write') {
      searchDps()
      // Restore value_map UI state — but don't overwrite if user just picked 'custom'
      const vm = n.data.value_map
      if (vm && typeof vm === 'object') {
        const mapStr = JSON.stringify(vm)
        const preset = VALUE_MAP_PRESETS.value.find(p => p.map && JSON.stringify(p.map) === mapStr)
        valueMapPreset.value = preset?.key ?? 'custom'
        valueMapCustom.value = preset ? '' : JSON.stringify(vm, null, 2)
      } else if (valueMapPreset.value !== 'custom') {
        // Only reset to empty if the user hasn't actively chosen 'custom'
        valueMapPreset.value = ''
        valueMapCustom.value = ''
      }
    }
  }
}, { immediate: true })

// Check the Trigger expression whenever it changes, debounced (#1567).
watch(() => [isCronNode.value, localData.value.cron], scheduleCronCheck, { immediate: true })
onBeforeUnmount(() => clearTimeout(cronCheckTimer))

watch(() => localData.value.url, () => {
  urlTargetDecision.value = null
  urlTargetMsg.value = null
})

// ── Preset / formula handlers ──────────────────────────────────────────────
function onPresetChange(e) {
  const val = e.target.value
  if (val && val !== '__custom__') {
    localData.value.value_formula = val
    emitUpdate()
  }
}
function onFormulaInput() { /* formulaPreset computed switches to __custom__ */ }

function onOutputPresetChange(e) {
  const val = e.target.value
  if (val && val !== '__custom__') {
    localData.value.output_formula = val
    emitUpdate()
  }
}

function onValueMapPresetChange() {
  valueMapCustomError.value = ''
  if (valueMapPreset.value === 'custom') {
    // Nur Textarea anzeigen, noch nichts speichern — value_map bleibt wie sie ist
    valueMapCustom.value = ''
    return
  }
  valueMapCustom.value = ''
  const preset = VALUE_MAP_PRESETS.value.find(p => p.key === valueMapPreset.value)
  localData.value.value_map = preset?.map ?? null
  emitUpdate()
}

function onExtractorPathSelect(e) {
  const path = e.target.value
  if (!path || !props.node) return
  const isJson = props.node.type === 'json_extractor'
  const pathList = isJson ? jsonPaths.value : xmlPaths.value
  const updateFn = isJson ? updateJsonPath : updateXmlPath
  const saveFn   = isJson ? _saveJsonPaths : _saveXmlPaths

  // Fill the active row, or last row, or add a new row
  let target = activeExtractorRow.value
  if (target === null || target >= pathList.length) {
    target = pathList.length - 1
  }
  if (target >= 0) {
    updateFn(target, 'path', path)
    activeExtractorRow.value = target
  } else {
    // No rows yet — add one
    saveFn([{ label: t('logic.nodeConfig.extractor.valueN', { n: 1 }), path }])
    activeExtractorRow.value = 0
  }
  e.target.value = ''
  activeExtractorRow.value = null
}

function onExtractorControlsFocusOut(e) {
  // Keep the selected row while focus moves between the shared picker and any
  // output controls, including reverse keyboard traversal through a row.
  // Clear it once focus leaves the complete control group.
  if (e.currentTarget.contains(e.relatedTarget)) return
  activeExtractorRow.value = null
}

function onValueMapCustomInput(e) {
  const val = e.target.value.trim()
  if (!val) { valueMapCustomError.value = ''; return }
  try {
    JSON.parse(val)
    valueMapCustomError.value = ''
  } catch (err) {
    valueMapCustomError.value = t('logic.nodeConfig.invalidJson', { msg: err.message })
  }
}

function onValueMapCustomChange() {
  valueMapCustomError.value = ''
  try {
    localData.value.value_map = JSON.parse(valueMapCustom.value)
  } catch (e) {
    valueMapCustomError.value = t('logic.nodeConfig.invalidJson', { msg: e.message })
    localData.value.value_map = null
  }
  emitUpdate()
}

// ── DataPoint picker ───────────────────────────────────────────────────────
// Read-only system DataPoints (#1370) can be read, never written: no write target.
function writableDps(items) {
  return items.filter(dp => !dp.system)
}

async function searchDps() {
  try {
    const { data } = dpSearch.value.length < 1
      ? await dpApi.list(0, 50)
      : await searchApi.search({ q: dpSearch.value, size: 50 })
    const items = data.items || data
    dpResults.value = isWrite.value ? writableDps(items) : items
  } catch { dpResults.value = [] }
}

function selectDp(dp) {
  localData.value.datapoint_id   = dp.id
  localData.value.datapoint_name = dp.name
  dpSearch.value  = dp.name
  dpResults.value = []
  emitUpdate()
}

function syncSequencePickerState() { sequenceSearches.value = sequenceSteps.value.map(step => step.datapoint_name || ''); sequenceDpResults.value = sequenceSteps.value.map(() => []) }
function onSequenceSearchInput(index) { const steps = [...sequenceSteps.value]; if (steps[index]?.datapoint_id && sequenceSearches.value[index] !== steps[index].datapoint_name) { sequenceSearchDrafts.value[index] = sequenceSearches.value[index]; steps[index] = { ...steps[index], datapoint_id: '', datapoint_name: '' }; localData.value.steps = steps; emitUpdate() }; searchSequenceDps(index, sequenceSearches.value[index]) }
function saveSequenceSteps() { localData.value.steps = sequenceSteps.value; syncSequencePickerState(); emitUpdate() }
function addSequenceStep() { localData.value.steps = [...sequenceSteps.value, { datapoint_id: '', datapoint_name: '', value: '', delay_ms: 0 }]; syncSequencePickerState(); emitUpdate() }
function removeSequenceStep(index) { const steps = [...sequenceSteps.value]; steps.splice(index, 1); localData.value.steps = steps; syncSequencePickerState(); emitUpdate() }
function duplicateSequenceStep(index) { const steps = [...sequenceSteps.value]; steps.splice(index + 1, 0, { ...steps[index] }); localData.value.steps = steps; syncSequencePickerState(); emitUpdate() }
function moveSequenceStep(index, delta) { const target = index + delta; if (target < 0 || target >= sequenceSteps.value.length) return; const steps = [...sequenceSteps.value]; [steps[index], steps[target]] = [steps[target], steps[index]]; localData.value.steps = steps; syncSequencePickerState(); emitUpdate() }
function applySequencePreset() { localData.value.steps = [{ datapoint_id: '', datapoint_name: '', value: true, delay_ms: 500 }, { datapoint_id: '', datapoint_name: '', value: false, delay_ms: 500 }]; syncSequencePickerState(); emitUpdate() }
async function searchSequenceDps(index, query) { try { const { data } = (query || '').length < 1 ? await dpApi.list(0, 50) : await searchApi.search({ q: query, size: 50 }); const next = sequenceDpResults.value.slice(); next[index] = writableDps(data.items || data); sequenceDpResults.value = next } catch { sequenceDpResults.value = [] } }
function selectSequenceDp(index, dp) { const steps = [...sequenceSteps.value]; steps[index] = { ...steps[index], datapoint_id: dp.id, datapoint_name: dp.name }; localData.value.steps = steps; sequenceSearchDrafts.value[index] = ''; sequenceSearches.value[index] = dp.name; const next = sequenceDpResults.value.slice(); next[index] = []; sequenceDpResults.value = next; emitUpdate() }

function normaliseUrlTargetInput(value) {
  const trimmed = (value || '').trim()
  if (!trimmed || /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed)) return trimmed
  return `http://${trimmed}`
}

async function checkApiClientUrlTarget() {
  if (!localData.value.url) return
  urlTargetChecking.value = true
  urlTargetDecision.value = null
  urlTargetMsg.value = null
  try {
    const checkedUrl = normaliseUrlTargetInput(localData.value.url)
    if (checkedUrl !== localData.value.url) {
      localData.value.url = checkedUrl
      emitUpdate()
    }
    const { data } = await securityApi.checkUrlTarget({
      url: checkedUrl,
    })
    urlTargetDecision.value = data
  } catch (e) {
    urlTargetMsg.value = { ok: false, text: e.response?.data?.detail ?? t('common.error') }
  } finally {
    urlTargetChecking.value = false
  }
}

async function allowApiClientTarget() {
  const target = urlTargetDecision.value?.suggested_target
  if (!target) return
  urlTargetSaving.value = true
  urlTargetMsg.value = null
  try {
    await securityApi.addUrlTarget({ target, reason: t('logic.nodeConfig.apiClient.defaultAllowReason') })
    urlTargetMsg.value = { ok: true, text: t('logic.nodeConfig.apiClient.allowSaved') }
    await checkApiClientUrlTarget()
  } catch (e) {
    urlTargetMsg.value = { ok: false, text: e.response?.data?.detail ?? t('common.saveError') }
  } finally {
    urlTargetSaving.value = false
  }
}

async function loadMessageArchives() {
  try {
    const { data } = await messageArchivesApi.list()
    messageArchives.value = Array.isArray(data) ? data : (data?.archives ?? [])
  } catch {
    messageArchives.value = []
  }
}

async function loadMessageAdapters() {
  try {
    const { data } = await adapterApi.listInstances()
    messageAdapters.value = (Array.isArray(data) ? data : []).filter(instance => instance.adapter_type === 'MESSAGE' && instance.enabled)
  } catch {
    messageAdapters.value = []
  }
}

function onNotificationAdapterChange() {
  localData.value.providers = []
  emitUpdate()
}

function notificationTargetSelected(target) {
  const refs = Array.isArray(localData.value.providers) ? localData.value.providers : []
  return refs.some(ref => ref.provider === target.provider && ref.target === target.target)
}

function toggleNotificationTarget(target, selected) {
  const validKeys = new Set(notificationTargets.value.map(item => item.key))
  const refs = (Array.isArray(localData.value.providers) ? localData.value.providers : [])
    .filter(ref => validKeys.has(`${ref.provider}/${ref.target}`))
  localData.value.providers = selected
    ? [...refs.filter(ref => ref.provider !== target.provider || ref.target !== target.target), { provider: target.provider, target: target.target }]
    : refs.filter(ref => ref.provider !== target.provider || ref.target !== target.target)
  emitUpdate()
}

// ── Block name (issue #1157) ───────────────────────────────────────────────
// Default title of the block type — the placeholder of the rename field and
// the secondary type line, shown when no custom name is set.
const defaultNodeTitle = computed(() => {
  const key = `logic.nodeTypes.${props.node?.type}`
  return te(key) ? t(key) : (nodeDef.value?.label ?? props.node?.type)
})

function onNodeLabelChange() {
  const next = String(localData.value.label ?? '').trim()
  localData.value.label = next
  // Committing an untouched field (Enter on a block that was never renamed)
  // must not write an empty `label` into the block and trigger a save.
  if (next === String(props.node.data.label ?? '').trim()) return
  emitUpdate()
}

// ── Emit ───────────────────────────────────────────────────────────────────
function emitUpdate() {
  emit('update', { ...localData.value })
}

function onSchemaFieldChange(key, schema) {
  if (schema.type === 'number' || schema.type === 'integer') {
    emitBoundedUpdate(key, schema)
    return
  }
  emitUpdate()
}

function emitBoundedUpdate(key, schema) {
  if (key === 'max_payload_size_mb') {
    localData.value[key] = normaliseIcalPayloadSize(localData.value[key])
    emitUpdate()
    return
  }
  const rawValue = localData.value[key]
  if (rawValue === '' || rawValue === null || rawValue === undefined) {
    emitUpdate()
    return
  }

  const value = Number(rawValue)
  if (Number.isFinite(value)) {
    const minimum = schema.min ?? schema.minimum
    const maximum = schema.max ?? schema.maximum
    let bounded = value
    if (minimum !== undefined) bounded = Math.max(minimum, bounded)
    if (maximum !== undefined) bounded = Math.min(maximum, bounded)
    if (schema.type === 'integer') bounded = Math.round(bounded)
    localData.value[key] = bounded
  }
  emitUpdate()
}
</script>

<style scoped>
.tab-btn {
  flex: 1;
  padding: 8px 4px 6px;
  font-size: 11px;
  font-weight: 500;
  color: #475569;
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  cursor: pointer;
  transition: color .15s, border-color .15s;
  white-space: nowrap;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  /* Four tabs (DataPoint setting tabs + debug values) must still fit into the
     narrowest panel width, so labels shrink and ellipsize instead of pushing
     the bar wider than the panel. */
  min-width: 0;
}
.tab-btn__label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tab-btn:hover   { color: #334155; }
.tab-btn--active { color: #0f172a; border-bottom-color: #0d9488; }
.tab-dot { color: #0d9488; font-size: 14px; line-height: 1; }
.tab-btn--debug              { color: #b45309; }
.tab-btn--debug:hover        { color: #92400e; }
.tab-btn--debug.tab-btn--active { color: #b45309; border-bottom-color: #f59e0b; }

:global(.dark) .tab-btn          { color: #64748b; }
:global(.dark) .tab-btn:hover    { color: #94a3b8; }
:global(.dark) .tab-btn--active  { color: #e2e8f0; border-bottom-color: #14b8a6; }
:global(.dark) .tab-dot          { color: #14b8a6; }
:global(.dark) .tab-btn--debug                  { color: #d97706; }
:global(.dark) .tab-btn--debug:hover            { color: #fbbf24; }
:global(.dark) .tab-btn--debug.tab-btn--active  { color: #fbbf24; border-bottom-color: #f59e0b; }

.section-label {
  font-size: 9px;
  font-weight: 700;
  letter-spacing: .09em;
  text-transform: uppercase;
  color: #0d9488;
  margin-bottom: 4px;
}
:global(.dark) .section-label { color: #14b8a6; }

.form-group { display: flex; flex-direction: column; gap: 4px; }
.label      { font-size: 11px; font-weight: 500; color: #475569; }
:global(.dark) .label { color: #94a3b8; }

/* ── Cron builder ─────────────────────────────────────────────────────── */
.cron-grid {
  display: grid;
  grid-template-columns: repeat(6, 1fr);
  gap: 5px;
}
.cron-field {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}
.cron-field .input {
  width: 100%;
  min-width: 0;
  padding-left: 2px;
  padding-right: 2px;
}
.cron-field-label {
  font-size: 9px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: .05em;
  color: #475569;
}
:global(.dark) .cron-field-label { color: #64748b; }

.cron-field-hint {
  font-size: 8px;
  color: #64748b;
  white-space: nowrap;
}
:global(.dark) .cron-field-hint { color: #475569; }

.cron-legend {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 9px;
  color: #64748b;
}
:global(.dark) .cron-legend { color: #475569; }

.cron-legend code {
  color: #475569;
  font-size: 9px;
}
:global(.dark) .cron-legend code { color: #94a3b8; }

.extractor-output-row {
  background: var(--extractor-output-bg);
}

.rule-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border: 1px solid rgba(100, 116, 139, 0.35);
  border-radius: 8px;
  background: rgba(30, 41, 59, 0.35);
}

.extractor-output-index {
  color: var(--extractor-output-fg);
  opacity: .95;
}

.extractor-output-remove {
  color: var(--extractor-output-fg);
  opacity: .85;
  transition: color .15s, opacity .15s;
}

.extractor-output-remove:hover {
  color: #f87171;
  opacity: 1;
}
</style>
