<template>
  <div class="flex-1 overflow-y-auto p-4 flex flex-col gap-4" data-testid="math-rules-config">
    <p class="text-xs text-slate-500">{{ description }}</p>

    <div class="form-group">
      <label class="label">{{ $t('logic.nodeConfig.math_rules.input_count') }}</label>
      <input
        type="number"
        min="2" max="20" step="1"
        :value="inputCount"
        class="input text-xs"
        data-testid="math-rules-input-count"
        @change="setInputCount"
      />
    </div>

    <div class="flex flex-col gap-3">
      <div class="flex items-center justify-between">
        <span class="label">{{ $t('logic.nodeConfig.math_rules.rules') }}</span>
        <button class="btn-secondary btn-sm text-teal-400" data-testid="math-rule-add" @click="addRule">
          {{ $t('logic.nodeConfig.math_rules.add') }}
        </button>
      </div>

      <VueDraggable
        v-model="rules"
        :animation="150"
        handle=".math-rule-drag-handle"
        class="flex flex-col gap-3"
        data-testid="math-rule-list"
      >
        <div
          v-for="(rule, i) in rules"
          :key="rule.id"
          class="flex flex-col gap-1 rounded-lg border border-slate-300 dark:border-slate-600 p-2"
          :data-testid="'math-rule-' + i"
        >
          <div class="flex items-center gap-2">
            <span
              class="math-rule-drag-handle cursor-grab text-slate-400 select-none"
              :title="$t('logic.nodeConfig.math_rules.dragHint')"
            >⠿</span>
            <span class="text-xs font-mono text-slate-400 w-5 shrink-0" :data-testid="'math-rule-position-' + i">{{ i + 1 }}</span>
            <input
              :value="texts[i]"
              class="input text-xs font-mono flex-1 min-w-0"
              :class="{ 'border-red-500': issues[i].length }"
              :aria-label="$t('logic.nodeConfig.math_rules.expression', { n: i + 1 })"
              :aria-invalid="issues[i].length > 0"
              :data-testid="'math-rule-expression-' + i"
              @input="draft = { id: rule.id, text: $event.target.value }"
              @blur="draft = null"
              @change="setExpression(i, $event.target.value)"
            />
            <button
              class="text-xs text-red-400 hover:text-red-300 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
              :title="$t('logic.nodeConfig.math_rules.remove')"
              :aria-label="$t('logic.nodeConfig.math_rules.remove')"
              :disabled="rules.length === 1"
              :data-testid="'math-rule-remove-' + i"
              @click="removeRule(i)"
            >✕</button>
          </div>
          <p class="text-xs text-slate-500">
            {{ i === 0
              ? $t('logic.nodeConfig.math_rules.varsFirst', { n: inputCount })
              : $t('logic.nodeConfig.math_rules.varsNext', { n: inputCount, prev: i }) }}
          </p>
          <p
            v-for="issue in issues[i]"
            :key="issue.key + (issue.params.name ?? '')"
            class="text-xs text-red-500"
            :data-testid="'math-rule-issue-' + i"
          >{{ $t('logic.nodeConfig.math_rules.issues.' + issue.key, issue.params) }}</p>
        </div>
      </VueDraggable>

      <p class="text-xs text-slate-500">{{ $t('logic.nodeConfig.math_rules.resultHint') }}</p>
      <p class="text-xs text-slate-500">{{ $t('logic.nodeConfig.math_rules.functionsHint') }}</p>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { VueDraggable } from 'vue-draggable-plus'
import { mathRuleIssues, mathRules, mathRulesInputCount } from '@/utils/logicMathRules'

// Editor of the math_rules block (issue #1658). The list order is the
// execution order; the position number is display-only.
const props = defineProps({
  data:        { type: Object, required: true },
  description: { type: String, default: '' },
})
const emit = defineEmits(['update'])

const inputCount = computed(() => mathRulesInputCount(props.data.input_count))

const rules = computed({
  get: () => mathRules(props.data.rules),
  set: rows => emit('update', { ...props.data, rules: JSON.stringify(rows) }),
})

// Text being typed. It is checked live but stored only when the field is left:
// every update is saved and run, and `in1 * 1` on the way to `in1 * 10` is valid.
const draft = ref(null)
const texts = computed(() => rules.value.map(rule => (draft.value?.id === rule.id ? draft.value.text : rule.expression)))
const issues = computed(() => texts.value.map((text, i) => mathRuleIssues(text, i, inputCount.value)))

function setInputCount(event) {
  const count = mathRulesInputCount(event.target.value)
  // An out-of-range entry may leave the stored count, and so the binding, unchanged.
  event.target.value = count
  emit('update', { ...props.data, input_count: count })
}

function addRule() {
  const taken = new Set(rules.value.map(rule => rule.id))
  let n = rules.value.length + 1
  while (taken.has(`r${n}`)) n++
  rules.value = [...rules.value, { id: `r${n}`, expression: 'x' }]
}

function removeRule(i) {
  rules.value = rules.value.filter((_, idx) => idx !== i)
}

function setExpression(i, expression) {
  rules.value = rules.value.map((rule, idx) => (idx === i ? { ...rule, expression } : rule))
}
</script>
