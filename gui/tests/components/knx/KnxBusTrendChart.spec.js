import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import KnxBusTrendChart from '@/components/knx/KnxBusTrendChart.vue'

function bucket(minute, logical, repeated, extra = {}) {
  return {
    bucket_start: `2026-12-20T12:0${minute}:00+00:00`,
    frames_in: logical + repeated,
    repeated_in: repeated,
    logical_in: logical,
    frames_out: 1,
    confirmation_errors: 1,
    confirmation_timeouts: 0,
    parse_errors: 1,
    ...extra,
  }
}

function mountChart(buckets) {
  const pinia = createPinia()
  setActivePinia(pinia)
  return mount(KnxBusTrendChart, { props: { buckets }, global: { plugins: [pinia] } })
}

describe('KnxBusTrendChart (#1474)', () => {
  it('shows an empty state', () => {
    const wrapper = mountChart([])
    expect(wrapper.find('[data-testid="knx-bus-trend-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="knx-bus-trend-table"]').exists()).toBe(false)
  })

  it('stacks logical and repeated frames and offers a table', () => {
    const wrapper = mountChart([bucket(0, 10, 5), bucket(1, 0, 3), bucket(2, 4, 0), bucket(3, 0, 0, { logical_in: undefined, repeated_in: undefined })])
    // 2 + 1 + 1 visible segments plus one hit target per minute
    expect(wrapper.findAll('rect')).toHaveLength(4 + 4)
    const rows = wrapper.findAll('[data-testid="knx-bus-trend-table"] tbody tr')
    expect(rows).toHaveLength(4)
    expect(rows[0].text()).toContain('2')
  })

  it('shows a tooltip on hover and hides it on leave', async () => {
    const wrapper = mountChart([bucket(0, 10, 5), bucket(1, 2, 0)])
    await wrapper.find('[data-testid="knx-bus-trend-bar-1"]').trigger('mouseenter')
    const tooltip = wrapper.find('[data-testid="knx-bus-trend-tooltip"]')
    expect(tooltip.text()).toContain('Logische Telegramme: 2')
    expect(tooltip.text()).toContain('Wiederholte Frames: 0')
    await wrapper.find('.relative').trigger('mouseleave')
    expect(wrapper.find('[data-testid="knx-bus-trend-tooltip"]').exists()).toBe(false)
  })
})
