// @vitest-environment jsdom
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { getJwt, getWriteContext } from '@/api/client'
import WetterWidget from './Widget.vue'

const apiState = vi.hoisted(() => ({
  jwt: 'jwt-1',
  context: {
    pageId: 'page-1',
    sessionToken: 'session-1',
    definingId: 'def-1',
  },
}))

vi.mock('@/api/client', () => ({
  getJwt: vi.fn(() => apiState.jwt),
  getWriteContext: vi.fn(() => apiState.context),
}))

const i18nState = vi.hoisted(() => ({ locale: 'de' }))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({
    locale: { get value() { return i18nState.locale } },
    t: (key: string) => `t:${key}`,
  }),
}))

const getJwtMock = vi.mocked(getJwt)
const getWriteContextMock = vi.mocked(getWriteContext)

let wrapper: VueWrapper | null = null

function mountWidget(config: Record<string, unknown> = {}) {
  wrapper = mount(WetterWidget, {
    props: {
      config: {
        url: 'http://example.com/weather',
        refreshInterval: 600,
        ...config,
      },
      datapointId: null,
      value: null,
      statusValue: null,
      editorMode: false,
    },
    global: {
      mocks: {
        $t: (key: string) => key,
      },
    },
  })
  return wrapper
}

beforeEach(() => {
  // Widgets read the regional format from a Pinia store (issue #1073).
  setActivePinia(createPinia())
  apiState.jwt = 'jwt-1'
  apiState.context = {
    pageId: 'page-1',
    sessionToken: 'session-1',
    definingId: 'def-1',
  }
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: vi.fn().mockResolvedValue({
      timezone: 'Europe/Zurich',
      current: {
        dt: 1714000000,
        sunrise: 1713930000,
        sunset: 1713980000,
        temp: 14.5,
        feels_like: 12.3,
        humidity: 68,
        pressure: 1015,
        uvi: 3.2,
        visibility: 10000,
        wind_speed: 3.1,
        wind_deg: 200,
        clouds: 40,
        weather: [{ id: 802, main: 'Clouds', description: 'cloudy', icon: '03d' }],
      },
      daily: [],
    }),
  }))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('Wetter widget fetch auth', () => {
  it('sends JWT and protected-page context headers to the weather proxy', async () => {
    mountWidget()
    await flushPromises()

    const fetchMock = vi.mocked(fetch)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/weather/fetch?url=http%3A%2F%2Fexample.com%2Fweather')
    expect(fetchMock.mock.calls[0][1]).toMatchObject({
      headers: {
        Authorization: 'Bearer jwt-1',
        'X-Page-Id': 'page-1',
        'X-Session-Token': 'session-1',
      },
    })
    expect(getJwtMock).toHaveBeenCalledTimes(1)
    expect(getWriteContextMock).toHaveBeenCalledTimes(1)
  })
})

function respondWith(body: unknown) {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: vi.fn().mockResolvedValue(body),
  }))
}

const OPEN_METEO_BODY = {
  timezone: 'Europe/Zurich',
  current: {
    time: 1796817600, temperature_2m: 1.4, relative_humidity_2m: 92, apparent_temperature: -1.6,
    is_day: 1, weather_code: 73, cloud_cover: 100, pressure_msl: 1029.3,
    wind_speed_10m: 1.8, wind_direction_10m: 177, uv_index: null, visibility: null,
  },
  daily: {
    time: [1796770800, 1796857200, 1796943600],
    weather_code: [73, 63, 61],
    temperature_2m_max: [5.0, 7.9, 7.2],
    temperature_2m_min: [-0.7, 5.0, 2.4],
    precipitation_probability_max: [100, 80, 0],
    sunrise: [1796799648, 1796886105, 1796972560],
    sunset: [1796830506, 1796916903, 1797003303],
  },
}

describe('Wetter widget providers (#982)', () => {
  it('shows UV index and visibility from OpenWeatherMap without attribution', async () => {
    const w = mountWidget({ show_uvi: true, show_visibility: true })
    await flushPromises()

    expect(w.find('[data-testid="wetter-uvi"]').exists()).toBe(true)
    expect(w.find('[data-testid="wetter-visibility"]').text()).toContain('km')
    expect(w.find('[data-testid="wetter-attribution"]').exists()).toBe(false)
  })

  it('renders an Open-Meteo response through the WMO mapping', async () => {
    respondWith(OPEN_METEO_BODY)
    const w = mountWidget({ provider: 'open-meteo', show_uvi: true, show_visibility: true })
    await flushPromises()

    expect(w.find('[data-testid="wetter-temp"]').text()).toBe('1°C')
    expect(w.find('[data-testid="wetter-current"]').text()).toContain('t:widgets.wetter.wmo.73')
    expect(w.find('[data-testid="wetter-location"]').text()).toBe('Zurich')
    // Das Modell liefert weder UV-Index noch Sichtweite: Werte ausblenden statt 0 zeigen.
    expect(w.find('[data-testid="wetter-uvi"]').exists()).toBe(false)
    expect(w.find('[data-testid="wetter-visibility"]').exists()).toBe(false)
    expect(w.findAll('[data-testid="wetter-forecast-day"]')).toHaveLength(2)
    const attribution = w.find('[data-testid="wetter-attribution"]').text()
    expect(attribution).toContain('widgets.wetter.attributionOpenMeteo')
    expect(attribution).not.toContain('widgets.wetter.attributionMeteoSwiss')
  })

  it('credits MeteoSwiss for the MeteoSwiss model', async () => {
    respondWith(OPEN_METEO_BODY)
    const w = mountWidget({ provider: 'meteoswiss' })
    await flushPromises()

    const attribution = w.find('[data-testid="wetter-attribution"]').text()
    expect(attribution).toContain('widgets.wetter.attributionOpenMeteo')
    expect(attribution).toContain('widgets.wetter.attributionMeteoSwiss')
  })

  it('reports an Open-Meteo response without weather data as error', async () => {
    respondWith({ error: true, reason: 'nope' })
    const w = mountWidget({ provider: 'open-meteo' })
    await flushPromises()

    expect(w.text()).toContain('t:widgets.wetter.invalidResponse')
    expect(w.find('[data-testid="wetter-current"]').exists()).toBe(false)
  })

  it('uses the forecast location date for the weekday label', async () => {
    respondWith(OPEN_METEO_BODY)
    const w = mountWidget({ provider: 'open-meteo' })
    await flushPromises()

    const forecastStart = new Date(OPEN_METEO_BODY.daily.time[1] * 1000)
    const weekday = forecastStart.toLocaleDateString('de', {
      weekday: 'short', timeZone: 'Europe/Zurich',
    })
    expect(w.find('[data-testid="wetter-forecast-day"]').text()).toContain(weekday)
  })

  it('labels the forecast day of a location far ahead of the browser zone', async () => {
    // Local midnight on Kiritimati (UTC+14) is still the previous day almost everywhere else.
    const midnight = Date.UTC(2026, 11, 10) / 1000 - 14 * 3600
    respondWith({
      ...OPEN_METEO_BODY,
      timezone: 'Pacific/Kiritimati',
      daily: { ...OPEN_METEO_BODY.daily, time: [midnight - 86400, midnight, midnight + 86400] },
    })
    const w = mountWidget({ provider: 'open-meteo' })
    await flushPromises()

    // 2026-12-10 is a Thursday at the forecast location
    expect(w.find('[data-testid="wetter-forecast-day"]').text()).toContain('Do')
  })

  it('falls back to the browser zone without or with an unknown forecast timezone', async () => {
    const browserDay = new Date(OPEN_METEO_BODY.daily.time[1] * 1000).toLocaleDateString('de', { weekday: 'short' })
    for (const timezone of ['', 'Not/AZone']) {
      respondWith({ ...OPEN_METEO_BODY, timezone })
      const w = mountWidget({ provider: 'open-meteo' })
      await flushPromises()
      expect(w.find('[data-testid="wetter-forecast-day"]').text()).toContain(browserDay)
      w.unmount()
    }
  })

  it('labels the weekday in German when the UI language is not set yet', async () => {
    i18nState.locale = ''
    try {
      respondWith({ ...OPEN_METEO_BODY, timezone: 'Pacific/Kiritimati' })
      const w = mountWidget({ provider: 'open-meteo' })
      await flushPromises()
      const day = new Date(OPEN_METEO_BODY.daily.time[1] * 1000)
      expect(w.find('[data-testid="wetter-forecast-day"]').text())
        .toContain(day.toLocaleDateString('de', { weekday: 'short', timeZone: 'Pacific/Kiritimati' }))
    } finally {
      i18nState.locale = 'de'
    }
  })
})
