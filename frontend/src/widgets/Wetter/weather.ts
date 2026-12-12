// Wetterdienste des Wetter-Widgets (Issue #982).
//
// Das Widget arbeitet intern mit dem Datenmodell der OpenWeatherMap One Call
// API 3.0 (`WeatherData`). Open-Meteo-Antworten werden hier in dieses Modell
// übersetzt, damit die Darstellung für alle Dienste dieselbe bleibt.

export interface WeatherCondition {
  id: number
  main: string
  description: string
  icon: string
}

export interface WeatherCurrent {
  dt: number
  sunrise: number
  sunset: number
  temp: number
  feels_like: number
  humidity: number
  pressure: number
  // Open-Meteo liefert für das MeteoSwiss-Modell weder UV-Index noch Sichtweite.
  uvi: number | null
  visibility: number | null
  wind_speed: number
  wind_deg: number
  clouds: number
  weather: WeatherCondition[]
}

export interface WeatherDaily {
  dt: number
  temp: { min: number; max: number; day: number }
  weather: WeatherCondition[]
  pop: number
  sunrise: number
  sunset: number
}

export interface WeatherAlert {
  sender_name: string
  event: string
  start: number
  end: number
  description: string
}

export interface WeatherData {
  timezone: string
  current: WeatherCurrent
  daily: WeatherDaily[]
  alerts?: WeatherAlert[]
}

// ── Dienste ────────────────────────────────────────────────────────────────────

export type WeatherProvider = 'openweathermap' | 'open-meteo' | 'meteoswiss'

export const WEATHER_PROVIDERS: readonly WeatherProvider[] = ['open-meteo', 'meteoswiss', 'openweathermap']

/**
 * Dienst eines Widgets. Widgets aus der Zeit vor #982 haben kein `provider`-Feld:
 * mit URL sind sie OpenWeatherMap-Widgets, ohne URL waren sie noch nicht
 * eingerichtet und starten mit Open-Meteo, das keinen API-Key braucht.
 */
export function resolveProvider(config: Record<string, unknown>): WeatherProvider {
  const stored = config.provider
  if (typeof stored === 'string' && (WEATHER_PROVIDERS as readonly string[]).includes(stored)) {
    return stored as WeatherProvider
  }
  return String(config.url ?? '').trim() ? 'openweathermap' : 'open-meteo'
}

export function isOpenMeteoProvider(provider: WeatherProvider): boolean {
  return provider !== 'openweathermap'
}

// ── Open-Meteo-URL ─────────────────────────────────────────────────────────────

export const OPEN_METEO_FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'

const CURRENT_FIELDS = [
  'temperature_2m', 'apparent_temperature', 'relative_humidity_2m', 'is_day', 'weather_code',
  'cloud_cover', 'pressure_msl', 'wind_speed_10m', 'wind_direction_10m', 'uv_index', 'visibility',
]
const DAILY_FIELDS = [
  'weather_code', 'temperature_2m_max', 'temperature_2m_min', 'precipitation_probability_max',
  'sunrise', 'sunset',
]

function coordinate(value: unknown, limit: number): string | null {
  if (value === null || value === undefined || value === '') return null
  const n = Number(value)
  if (!Number.isFinite(n) || Math.abs(n) > limit) return null
  return String(Number(n.toFixed(4)))
}

/**
 * Baut die Open-Meteo-Abfrage aus den Koordinaten. Leerer String, solange die
 * Koordinaten fehlen oder ungültig sind — das Widget gilt dann als nicht eingerichtet.
 */
export function buildOpenMeteoUrl(
  provider: WeatherProvider,
  latitude: unknown,
  longitude: unknown,
  units: string,
): string {
  const lat = coordinate(latitude, 90)
  const lon = coordinate(longitude, 180)
  if (lat === null || lon === null) return ''
  const params = new URLSearchParams({
    latitude: lat,
    longitude: lon,
    current: CURRENT_FIELDS.join(','),
    daily: DAILY_FIELDS.join(','),
    timezone: 'auto',
    timeformat: 'unixtime',
    forecast_days: '8',
    wind_speed_unit: units === 'imperial' ? 'mph' : 'ms',
    temperature_unit: units === 'imperial' ? 'fahrenheit' : 'celsius',
  })
  if (provider === 'meteoswiss') params.set('models', 'meteoswiss_icon_seamless')
  return `${OPEN_METEO_FORECAST_URL}?${params.toString()}`
}

// ── WMO-Wettercode → OWM-Iconcode + Text ───────────────────────────────────────

/** Alle WMO-Codes, die Open-Meteo liefert; je einer hat einen Text unter `widgets.wetter.wmo.<code>`. */
export const WMO_CODES: readonly number[] = [
  0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
  80, 81, 82, 85, 86, 95, 96, 99,
]

function wmoIconBase(code: number): string {
  if (code === 0) return '01'
  if (code === 1) return '02'
  if (code === 2) return '03'
  if (code === 3) return '04'
  if (code === 45 || code === 48) return '50'
  if (code >= 51 && code <= 57) return '09'
  if (code >= 61 && code <= 67) return '10'
  if (code >= 71 && code <= 77) return '13'
  if (code >= 80 && code <= 82) return '09'
  if (code === 85 || code === 86) return '13'
  if (code >= 95 && code <= 99) return '11'
  return ''
}

function condition(code: unknown, isDay: boolean, describe: (key: string) => string): WeatherCondition {
  const n = typeof code === 'number' ? code : -1
  const base = wmoIconBase(n)
  return {
    id: n,
    main: '',
    description: WMO_CODES.includes(n) ? describe(`widgets.wetter.wmo.${n}`) : '',
    icon: base ? base + (isDay ? 'd' : 'n') : '',
  }
}

// ── Open-Meteo-Antwort → WeatherData ───────────────────────────────────────────

type Series = Array<number | null> | undefined

interface OpenMeteoResponse {
  timezone?: string
  current?: Record<string, number | null>
  daily?: Record<string, Series>
}

function num(value: number | null | undefined): number {
  return typeof value === 'number' ? value : 0
}

function optionalNum(value: number | null | undefined): number | null {
  return typeof value === 'number' ? value : null
}

/**
 * Übersetzt eine Open-Meteo-Antwort (`timeformat=unixtime`) in `WeatherData`.
 * `null`, wenn die Antwort kein `current`/`daily` enthält. Tage ohne
 * Temperaturwerte — beim MeteoSwiss-Modell alle nach Tag 5 — entfallen.
 */
export function parseOpenMeteo(raw: unknown, describe: (key: string) => string): WeatherData | null {
  const data = raw as OpenMeteoResponse | null
  const current = data?.current
  const daily = data?.daily
  if (!current || !Array.isArray(daily?.time)) return null

  const at = (series: Series, i: number) => series?.[i] ?? null
  const days: WeatherDaily[] = []
  daily.time.forEach((time, i) => {
    const max = at(daily.temperature_2m_max, i)
    const min = at(daily.temperature_2m_min, i)
    if (time === null || max === null || min === null) return
    days.push({
      dt: time,
      temp: { min, max, day: max },
      weather: [condition(at(daily.weather_code, i), true, describe)],
      pop: num(at(daily.precipitation_probability_max, i)) / 100,
      sunrise: num(at(daily.sunrise, i)),
      sunset: num(at(daily.sunset, i)),
    })
  })

  return {
    timezone: data.timezone ?? '',
    current: {
      dt: num(current.time),
      sunrise: num(at(daily.sunrise, 0)),
      sunset: num(at(daily.sunset, 0)),
      temp: num(current.temperature_2m),
      feels_like: num(current.apparent_temperature),
      humidity: num(current.relative_humidity_2m),
      pressure: Math.round(num(current.pressure_msl)),
      uvi: optionalNum(current.uv_index),
      visibility: optionalNum(current.visibility),
      wind_speed: num(current.wind_speed_10m),
      wind_deg: num(current.wind_direction_10m),
      clouds: num(current.cloud_cover),
      weather: [condition(current.weather_code, current.is_day !== 0, describe)],
    },
    daily: days,
  }
}
