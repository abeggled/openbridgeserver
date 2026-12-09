// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import WetterConfig from './Config.vue'

const OWM_URL = 'https://api.openweathermap.org/data/3.0/onecall?lat=47.37&lon=8.54&appid=k&units=metric'

function mountConfig(modelValue: Record<string, unknown>) {
  return mount(WetterConfig, {
    props: { modelValue },
    global: { mocks: { $t: (key: string) => key } },
  })
}

function lastEmitted(wrapper: ReturnType<typeof mountConfig>): Record<string, unknown> {
  const events = wrapper.emitted('update:modelValue') ?? []
  expect(events.length).toBeGreaterThan(0)
  return events[events.length - 1][0] as Record<string, unknown>
}

describe('Wetter config providers (#982)', () => {
  it('starts an unconfigured widget with Open-Meteo coordinates', () => {
    const w = mountConfig({})

    expect((w.find('[data-testid="wetter-provider"]').element as HTMLSelectElement).value).toBe('open-meteo')
    expect(w.find('[data-testid="wetter-latitude"]').exists()).toBe(true)
    expect(w.text()).toContain('widgets.wetter.providerHints.open-meteo')
    expect(w.text()).not.toContain('widgets.wetter.apiUrl')
    expect(w.text()).not.toContain('widgets.wetter.unitsHint')
    expect(w.text()).not.toContain('widgets.wetter.showAlerts')
  })

  it('keeps a legacy OpenWeatherMap widget on its URL', () => {
    const w = mountConfig({ url: OWM_URL })

    expect((w.find('[data-testid="wetter-provider"]').element as HTMLSelectElement).value).toBe('openweathermap')
    expect(w.find('[data-testid="wetter-latitude"]').exists()).toBe(false)
    expect(w.text()).toContain('widgets.wetter.apiUrl')
    expect(w.text()).toContain('widgets.wetter.unitsHint')
    expect(w.text()).toContain('widgets.wetter.showAlerts')
  })

  it('builds the Open-Meteo URL from the coordinates', async () => {
    const w = mountConfig({ provider: 'open-meteo' })

    await w.find('[data-testid="wetter-latitude"]').setValue('47.3769')
    await w.find('[data-testid="wetter-longitude"]').setValue('8.5417')

    const cfg = lastEmitted(w)
    expect(cfg.provider).toBe('open-meteo')
    expect(cfg.latitude).toBe(47.3769)
    const url = new URL(cfg.url as string)
    expect(url.origin + url.pathname).toBe('https://api.open-meteo.com/v1/forecast')
    expect(url.searchParams.get('latitude')).toBe('47.3769')
    expect(url.searchParams.get('longitude')).toBe('8.5417')
    expect(url.searchParams.has('models')).toBe(false)
  })

  it('switches between MeteoSwiss and OpenWeatherMap without losing the OWM URL', async () => {
    const w = mountConfig({ url: OWM_URL, latitude: 46.95, longitude: 7.44 })

    await w.find('[data-testid="wetter-provider"]').setValue('meteoswiss')
    const swiss = new URL(lastEmitted(w).url as string)
    expect(swiss.searchParams.get('models')).toBe('meteoswiss_icon_seamless')
    expect(swiss.searchParams.get('latitude')).toBe('46.95')

    await w.find('[data-testid="wetter-provider"]').setValue('openweathermap')
    expect(lastEmitted(w)).toMatchObject({ provider: 'openweathermap', url: OWM_URL })
  })

  it('emits an empty URL while coordinates are missing', async () => {
    const w = mountConfig({ provider: 'meteoswiss', latitude: 46.95 })

    await w.find('select:not([data-testid])').setValue('imperial')
    expect(lastEmitted(w)).toMatchObject({ provider: 'meteoswiss', units: 'imperial', url: '' })
  })
})
