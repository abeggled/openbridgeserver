// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import LichtConfig from './Config.vue'

function mountConfig(modelValue: Record<string, unknown>) {
  return mount(LichtConfig, {
    props: { modelValue },
    global: {
      mocks: { $t: (key: string) => key },
      stubs: {
        DataPointPicker: { props: ['label', 'modelValue'], template: '<div class="dp-picker">{{ label }}</div>' },
      },
    },
  })
}

function pickerLabels(w: ReturnType<typeof mountConfig>): string[] {
  return w.findAll('.dp-picker').map(p => p.text())
}

describe('Licht config — switch mode (#1373)', () => {
  it('offers the switch mode only for colour lights', () => {
    expect(mountConfig({ mode: 'dimm' }).find('[data-testid="licht-switch-mode"]').exists()).toBe(false)
    expect(mountConfig({ mode: 'rgb' }).find('[data-testid="licht-switch-mode"]').exists()).toBe(true)
  })

  it('defaults to the switching object with status', () => {
    const w = mountConfig({ mode: 'rgbw' })
    expect((w.find('[data-testid="licht-switch-mode"]').element as HTMLSelectElement).value).toBe('switch')
    expect(w.find('[data-testid="licht-switch-mode-hint"]').exists()).toBe(false)
    expect(pickerLabels(w)).toContain('widgets.licht.dpSwitchSend')
    expect(pickerLabels(w)).toContain('widgets.licht.dpSwitchStatus')
  })

  it('switching to colour channels hides the switch status and marks the switch optional', async () => {
    const w = mountConfig({ mode: 'rgb' })
    await w.find('[data-testid="licht-switch-mode"]').setValue('channels')
    await nextTick()

    expect(w.find('[data-testid="licht-switch-mode-hint"]').text()).toBe('widgets.licht.switchModeChannelsHint')
    expect(pickerLabels(w)).toContain('widgets.licht.dpSwitchSendOptional')
    expect(pickerLabels(w)).not.toContain('widgets.licht.dpSwitchStatus')
    const emitted = w.emitted('update:modelValue')!
    expect(emitted[emitted.length - 1][0]).toMatchObject({ color_switch_mode: 'channels' })
  })

  it('ignores a stored channel mode for lights without colour', () => {
    const w = mountConfig({ mode: 'dimm', color_switch_mode: 'channels' })
    expect(pickerLabels(w)).toContain('widgets.licht.dpSwitchStatus')
    expect(pickerLabels(w)).toContain('widgets.licht.dpSwitchSend')
  })
})
