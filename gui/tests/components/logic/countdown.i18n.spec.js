import { describe, it, expect } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import NodeConfigPanel from '@/components/logic/NodeConfigPanel.vue'
import de from '@/locales/de.json'
import en from '@/locales/en.json'
import es from '@/locales/es.json'
import fr from '@/locales/fr.json'
import gsw from '@/locales/gsw.json'
import it_ from '@/locales/it.json'

const CONFIG_SCHEMA = {
  restart_policy: { type: 'string', enum: ['restart', 'ignore', 'extend', 'restart_if_longer'], default: 'restart' },
  output_interval_s: { type: 'number', default: 1, min: 0.5 },
  text_format: { type: 'string', enum: ['hh:mm:ss', 'mm:ss', 'auto'], default: 'hh:mm:ss' },
  idle_text: { type: 'string', default: '00:00:00' },
  persist_state: { type: 'boolean', default: true },
  on_server_restart: {
    type: 'string',
    enum: ['resume', 'cancel'],
    default: 'resume',
    visible_when: { field: 'persist_state', not_in: [false] },
  },
}

const keyPaths = (value, prefix = '') =>
  typeof value === 'object'
    ? Object.entries(value).flatMap(([key, child]) => keyPaths(child, `${prefix}.${key}`))
    : [prefix]

const countdownStrings = messages => ({
  type: messages.logic.nodeTypes.countdown,
  description: messages.logic.nodeDescriptions.countdown,
  ports: messages.logic.portLabels.countdown,
  config: messages.logic.nodeConfig.countdown,
})

const mountPanel = data => mount(NodeConfigPanel, {
  props: {
    node: { id: 'cd', type: 'countdown', data },
    nodeTypes: [{ type: 'countdown', label: 'Countdown', description: 'x', config_schema: CONFIG_SCHEMA }],
    nodeOutputs: {},
  },
})

describe('countdown translations', () => {
  it.each([['en', en], ['es', es], ['fr', fr], ['gsw', gsw], ['it', it_]])('%s has every string de has', (_code, messages) => {
    expect(keyPaths(countdownStrings(messages))).toEqual(keyPaths(countdownStrings(de)))
  })

  it('labels every field and option in the settings panel', async () => {
    const w = mountPanel({})
    await flushPromises()
    const labels = w.findAll('label').map(label => label.text())
    for (const key of Object.keys(CONFIG_SCHEMA)) {
      expect(labels).toContain(de.logic.nodeConfig.countdown[key])
    }
    const options = w.findAll('option').map(option => option.text())
    expect(options).toEqual([
      'Neu starten', 'Ignorieren', 'Zeit addieren', 'Neu starten, wenn länger',
      'hh:mm:ss', 'mm:ss', 'Automatisch (Stunden nur bei Bedarf)',
      'Fortsetzen', 'Abbrechen',
    ])
  })

  it('hides the restart behaviour while the state is not kept', async () => {
    const w = mountPanel({ persist_state: false })
    await flushPromises()
    expect(w.text()).not.toContain('Nach Server-Neustart')
  })
})
