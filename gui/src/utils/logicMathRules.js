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
 * default rule; an empty or unreadable one is shown as one empty rule, and so
 * is every entry that is no rule (the backend fails on it).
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
  const rows = (Array.isArray(list) ? list : []).map(rule => (rule && typeof rule === 'object' && !Array.isArray(rule) ? rule : {}))
  if (!rows.length) return [{ id: 'r1', expression: '' }]
  const seen = new Set()
  return rows.map((rule, i) => {
    let id = String(rule.id || `r${i + 1}`)
    while (seen.has(id)) id = `${id}_`
    seen.add(id)
    return { ...rule, id, expression: String(rule.expression ?? '') }
  })
}

// Names outside text literals and comments. The lookbehind skips attributes
// (math.pi) and exponents (1e5).
const withoutText = expression => expression.replace(/'[^']*'|"[^"]*"|#.*/g, ' ')
const namesIn = code => [...code.matchAll(/(?<![\p{L}\p{N}_.])[\p{L}_][\p{L}\p{N}_]*/gu)]

/**
 * The edges without those into a math_rules input no rule uses: the backend
 * ignores them (`edges_in_use` in obs/logic/math_rules.py).
 */
export function mathRulesEdgesInUse(nodes, edges) {
  const used = new Map(nodes.filter(node => node.type === 'math_rules').map(node => {
    const names = new Set(mathRules(node.data?.rules).flatMap(rule => namesIn(withoutText(rule.expression)).map(match => match[0])))
    const count = mathRulesInputCount(node.data?.input_count)
    return [node.id, new Set(Array.from({ length: count }, (_, i) => `in${i + 1}`).filter(port => names.has(port)))]
  }))
  return edges.filter(edge => !used.has(edge.target) || used.get(edge.target).has(edge.targetHandle))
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
  const code = withoutText(expression)
  if (!code.trim()) return [{ key: 'empty', params: {} }]
  const issues = []
  const seen = new Set()
  for (const match of namesIn(code)) {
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
