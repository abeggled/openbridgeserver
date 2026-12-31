// Shared by the block card, the debug inspector and the editor of the
// math_rules block (issue #1658). Mirrors `_eval_math_rules` in
// obs/logic/executor.py.

const DEFAULT_RULES = [{ id: 'r1', expression: 'in1 + in2' }]

// Names an expression may use without a call: Python operators/literals and
// the constants of the math module.
const KNOWN_NAMES = new Set(['and', 'or', 'not', 'in', 'if', 'else', 'True', 'False', 'None', 'math', 'pi', 'e', 'tau', 'inf', 'nan'])

/** Number of inputs, limited to 2–20 like in the backend. */
export function mathRulesInputCount(value) {
  return Math.trunc(Math.max(2, Math.min(20, Number(value) || 2)))
}

/** Input ports in1..inN of a block. */
export function mathRulesInputPorts(data, t) {
  return Array.from({ length: mathRulesInputCount(data?.input_count) }, (_, i) => ({
    id: `in${i + 1}`,
    label: t('logic.ports.in_n', { n: i + 1 }),
  }))
}

/**
 * The stored rules as editor rows with unique ids. An unset list is the
 * default rule; an empty or unreadable one is shown as one empty rule.
 *
 * @param {unknown} raw  stored rule list (array or JSON string)
 * @returns {Array<{id: string, expression: string}>}
 */
export function mathRules(raw) {
  if (raw === undefined) return DEFAULT_RULES.map(rule => ({ ...rule }))
  let list = raw
  if (typeof raw === 'string') {
    try { list = JSON.parse(raw) } catch { list = [] }
  }
  const rows = (Array.isArray(list) ? list : []).filter(rule => rule && typeof rule === 'object' && !Array.isArray(rule))
  if (!rows.length) return [{ id: 'r1', expression: '' }]
  const seen = new Set()
  return rows.map((rule, i) => {
    let id = String(rule.id || `r${i + 1}`)
    while (seen.has(id)) id = `${id}_`
    seen.add(id)
    return { ...rule, id, expression: String(rule.expression ?? '') }
  })
}

/**
 * Invalid references of one rule, as locale keys below
 * `logic.nodeConfig.math_rules.issues`. Syntax and unknown functions are left
 * to the backend, which reports them with the rule number.
 *
 * @param {string} expression
 * @param {number} index  position of the rule, 0 = first
 * @param {number} count  number of inputs
 * @returns {Array<{key: string, params: object}>}
 */
export function mathRuleIssues(expression, index, count) {
  // Text literals and comments hold no variables.
  const code = expression.replace(/'[^']*'|"[^"]*"|#.*/g, ' ')
  if (!code.trim()) return [{ key: 'empty', params: {} }]
  const issues = []
  const seen = new Set()
  // The lookbehind skips attributes (math.pi) and exponents (1e5).
  for (const match of code.matchAll(/(?<![\p{L}\p{N}_.])[\p{L}_][\p{L}\p{N}_]*/gu)) {
    const name = match[0]
    if (seen.has(name)) continue
    seen.add(name)
    const input = /^in(\d+)$/.exec(name)
    if (input) {
      const n = Number(input[1])
      if (n < 1 || n > count || name !== `in${n}`) issues.push({ key: 'inputRange', params: { name, n: count } })
    } else if (name === 'x') {
      if (index === 0) issues.push({ key: 'noPrevious', params: {} })
    } else if (!KNOWN_NAMES.has(name) && !/^\s*\(/.test(code.slice(match.index + name.length))) {
      issues.push({ key: 'unknown', params: { name } })
    }
  }
  return issues
}
