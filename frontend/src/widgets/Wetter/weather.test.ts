import { describe, expect, it } from 'vitest'
import {
  buildOpenMeteoUrl,
  isOpenMeteoProvider,
  OPEN_METEO_FORECAST_URL,
  parseOpenMeteo,
  resolveProvider,
  WMO_CODES,
} from './weather'

const describe_ = (key: string) => `t:${key}`

function params(url: string): URLSearchParams {
  expect(url.startsWith(`${OPEN_METEO_FORECAST_URL}?`)).toBe(true)
  return new URL(url).searchParams
}

// Ausschnitt einer echten Antwort (Zürich, models=meteoswiss_icon_seamless,
// timeformat=unixtime): UV-Index und Sichtweite fehlen, ab Tag 6 nur noch Sonnenzeiten.
const METEOSWISS_RESPONSE = {
  timezone: 'Europe/Zurich',
  current: {
    time: 1796817600, interval: 900, temperature_2m: 1.4, relative_humidity_2m: 92,
    apparent_temperature: -1.6, is_day: 1, weather_code: 73, cloud_cover: 100,
    pressure_msl: 1029.3, wind_speed_10m: 1.8, wind_direction_10m: 177,
    uv_index: null, visibility: null,
  },
  daily: {
    time: [1796770800, 1796857200, 1796943600, 1797030000, 1797116400, 1797202800],
    weather_code: [73, 63, 61, 2, 51, null],
    temperature_2m_max: [5.0, 7.9, 7.2, 5.0, 7.0, null],
    temperature_2m_min: [-0.7, 5.0, 2.4, 1.3, 1.8, null],
    precipitation_probability_max: [100, 100, 100, 14, null, null],
    sunrise: [1796799648, 1796886105, 1796972560, 1797059014, 1797145466, 1797231916],
    sunset: [1796830506, 1796916903, 1797003303, 1797089706, 1797176112, 1797262520],
  },
}

describe('resolveProvider', () => {
  it('uses a stored, known provider', () => {
    expect(resolveProvider({ provider: 'meteoswiss', url: 'https://x' })).toBe('meteoswiss')
    expect(resolveProvider({ provider: 'openweathermap' })).toBe('openweathermap')
  })

  it('treats legacy widgets with a URL as OpenWeatherMap', () => {
    expect(resolveProvider({ url: 'https://api.openweathermap.org/data/3.0/onecall?appid=k' })).toBe('openweathermap')
    expect(resolveProvider({ provider: 'bogus', url: 'https://x' })).toBe('openweathermap')
    expect(resolveProvider({ provider: 42, url: 'https://x' })).toBe('openweathermap')
  })

  it('starts unconfigured widgets with Open-Meteo', () => {
    expect(resolveProvider({})).toBe('open-meteo')
    expect(resolveProvider({ url: '   ' })).toBe('open-meteo')
  })
})

describe('isOpenMeteoProvider', () => {
  it('is true for Open-Meteo and MeteoSwiss only', () => {
    expect(isOpenMeteoProvider('open-meteo')).toBe(true)
    expect(isOpenMeteoProvider('meteoswiss')).toBe(true)
    expect(isOpenMeteoProvider('openweathermap')).toBe(false)
  })
})

describe('buildOpenMeteoUrl', () => {
  it('builds a metric best-match query', () => {
    const p = params(buildOpenMeteoUrl('open-meteo', 47.376887, 8.541694, 'metric'))
    expect(p.get('latitude')).toBe('47.3769')
    expect(p.get('longitude')).toBe('8.5417')
    expect(p.get('timezone')).toBe('auto')
    expect(p.get('timeformat')).toBe('unixtime')
    expect(p.get('forecast_days')).toBe('8')
    expect(p.get('wind_speed_unit')).toBe('ms')
    expect(p.get('temperature_unit')).toBe('celsius')
    expect(p.get('current')).toContain('weather_code')
    expect(p.get('daily')).toContain('precipitation_probability_max')
    expect(p.has('models')).toBe(false)
  })

  it('selects the MeteoSwiss model and imperial units', () => {
    const p = params(buildOpenMeteoUrl('meteoswiss', '46.5', '-7', 'imperial'))
    expect(p.get('models')).toBe('meteoswiss_icon_seamless')
    expect(p.get('latitude')).toBe('46.5')
    expect(p.get('longitude')).toBe('-7')
    expect(p.get('wind_speed_unit')).toBe('mph')
    expect(p.get('temperature_unit')).toBe('fahrenheit')
  })

  it.each([
    [null, 8],
    [undefined, 8],
    ['', 8],
    ['abc', 8],
    [91, 8],
    [47, 181],
    [47, Number.NaN],
  ])('returns an empty URL for missing or invalid coordinates (%s, %s)', (lat, lon) => {
    expect(buildOpenMeteoUrl('open-meteo', lat, lon, 'metric')).toBe('')
  })
})

describe('parseOpenMeteo', () => {
  it('rejects responses without current or daily data', () => {
    expect(parseOpenMeteo(null, describe_)).toBeNull()
    expect(parseOpenMeteo({ daily: { time: [] } }, describe_)).toBeNull()
    expect(parseOpenMeteo({ current: {} }, describe_)).toBeNull()
    expect(parseOpenMeteo({ current: {}, daily: {} }, describe_)).toBeNull()
  })

  it('maps a MeteoSwiss response and drops days without temperatures', () => {
    const data = parseOpenMeteo(METEOSWISS_RESPONSE, describe_)!
    expect(data.timezone).toBe('Europe/Zurich')
    expect(data.current).toEqual({
      dt: 1796817600,
      sunrise: 1796799648,
      sunset: 1796830506,
      temp: 1.4,
      feels_like: -1.6,
      humidity: 92,
      pressure: 1029,
      uvi: null,
      visibility: null,
      wind_speed: 1.8,
      wind_deg: 177,
      clouds: 100,
      weather: [{ id: 73, main: '', description: 't:widgets.wetter.wmo.73', icon: '13d' }],
    })
    expect(data.daily).toHaveLength(5)
    expect(data.daily[1]).toEqual({
      dt: 1796857200,
      temp: { min: 5.0, max: 7.9, day: 7.9 },
      weather: [{ id: 63, main: '', description: 't:widgets.wetter.wmo.63', icon: '10d' }],
      pop: 1,
      sunrise: 1796886105,
      sunset: 1796916903,
    })
    // fehlende Niederschlagswahrscheinlichkeit → 0
    expect(data.daily[4].pop).toBe(0)
    expect(data.alerts).toBeUndefined()
  })

  it('keeps UV index and visibility when the model provides them', () => {
    const data = parseOpenMeteo({
      ...METEOSWISS_RESPONSE,
      current: { ...METEOSWISS_RESPONSE.current, uv_index: 0.45, visibility: 1680, is_day: 0, weather_code: 0 },
    }, describe_)!
    expect(data.current.uvi).toBe(0.45)
    expect(data.current.visibility).toBe(1680)
    expect(data.current.weather[0].icon).toBe('01n')
  })

  it('tolerates missing optional series, values and time zone', () => {
    const data = parseOpenMeteo({
      current: {},
      daily: { time: [1796770800, null], temperature_2m_max: [5, 6], temperature_2m_min: [1, 2] },
    }, describe_)!
    expect(data.timezone).toBe('')
    expect(data.daily).toHaveLength(1)
    expect(data.daily[0]).toMatchObject({ pop: 0, sunrise: 0, sunset: 0 })
    expect(data.daily[0].weather[0]).toEqual({ id: -1, main: '', description: '', icon: '' })
    expect(data.current).toMatchObject({ dt: 0, temp: 0, pressure: 0, sunrise: 0, uvi: null })
  })

  it('maps every WMO code to an icon and a translated text', () => {
    const icons: Record<number, string> = {}
    for (const code of WMO_CODES) {
      const data = parseOpenMeteo({ current: { weather_code: code, is_day: 1 }, daily: { time: [] } }, describe_)!
      const [condition] = data.current.weather
      expect(condition.description).toBe(`t:widgets.wetter.wmo.${code}`)
      icons[code] = condition.icon
    }
    expect(icons).toMatchObject({
      0: '01d', 1: '02d', 2: '03d', 3: '04d', 45: '50d', 48: '50d',
      51: '09d', 57: '09d', 61: '10d', 67: '10d', 71: '13d', 77: '13d',
      80: '09d', 82: '09d', 85: '13d', 86: '13d', 95: '11d', 99: '11d',
    })
    expect(Object.values(icons).every(icon => icon !== '')).toBe(true)
  })

  it('leaves unknown WMO codes without icon and text', () => {
    for (const code of [4, 58, 68, 78, 83, 87, 100]) {
      const data = parseOpenMeteo({ current: { weather_code: code }, daily: { time: [] } }, describe_)!
      expect(data.current.weather[0]).toMatchObject({ id: code, description: '', icon: '' })
    }
  })
})
