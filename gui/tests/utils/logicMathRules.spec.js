import { describe, it, expect } from 'vitest'
import { mathRuleIssues, mathRules, mathRulesInputCount, mathRulesInputPorts } from '@/utils/logicMathRules'

const keys = (...args) => mathRuleIssues(...args).map(i => i.key)

describe('logicMathRules', () => {
  it('limits the input count to 2–20', () => {
    expect([undefined, 'abc', 1, 2, 7.9, 20, 99].map(mathRulesInputCount)).toEqual([2, 2, 2, 2, 7, 20, 20])
    expect(mathRulesInputPorts(undefined, (k, p) => `IN ${p.n}`)).toEqual([{ id: 'in1', label: 'IN 1' }, { id: 'in2', label: 'IN 2' }])
  })

  it('reads arrays and JSON strings and always keeps one rule', () => {
    expect(mathRules(undefined)).toEqual([{ id: 'r1', expression: 'in1 + in2' }])
    for (const raw of [null, [], '[]', 'broken', '{}', [1, null, []]]) {
      expect(mathRules(raw)).toEqual([{ id: 'r1', expression: '' }])
    }
    expect(mathRules('[{"id":"a","expression":"in1"}]')).toEqual([{ id: 'a', expression: 'in1' }])
  })

  it('gives every rule a unique id and a text expression', () => {
    expect(mathRules([{ id: 'a', expression: 'in1' }, { id: 'a' }, { expression: 5 }])).toEqual([
      { id: 'a', expression: 'in1' }, { id: 'a_', expression: '' }, { id: 'r3', expression: '5' },
    ])
  })

  it('accepts valid references, functions, constants and operators', () => {
    expect(mathRuleIssues('round(in1 * math.pi + 1e5, 2) if in10 > 0 and not in2 else sqrt (pi)', 0, 10)).toEqual([])
    expect(mathRuleIssues("x + in1 # in99", 1, 2)).toEqual([])
    expect(mathRuleIssues("in1 if 'foo' == \"bar\" else 0", 0, 2)).toEqual([])
  })

  it('reports invalid references once each', () => {
    expect(mathRuleIssues('in11 + in11', 0, 10)).toEqual([{ key: 'inputRange', params: { name: 'in11', n: 10 } }])
    expect(keys('in0 + in01', 0, 10)).toEqual(['inputRange', 'inputRange'])
    expect(keys('x + 1', 0, 2)).toEqual(['noPrevious'])
    expect(mathRuleIssues('a + größe', 1, 2)).toEqual([
      { key: 'unknown', params: { name: 'a' } }, { key: 'unknown', params: { name: 'größe' } },
    ])
    expect(keys('  ', 0, 2)).toEqual(['empty'])
  })
})
