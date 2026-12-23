// Seasonal greetings for the Admin GUI.
//
// Every holiday is treated alike: a symbol and a one-line greeting, shown from
// the day before to the day after its main date. The three-day window also
// absorbs regional differences (the Islamic calendar is observed a day apart
// in different countries, Diwali's date depends on the longitude).
//
// The project's own birthday is shown on the day itself only.
//
// Dates are those of the browser's local calendar day. Pure functions only:
// the greetings are returned as locale keys and translated at the call site.

export const OBS_BIRTHDAY = { year: 2026, month: 3, day: 26 }
// Where the birthday greeting links to; the same page in every language.
export const OBS_BIRTHDAY_URL = 'https://www.open-bridge.io/birthday'

// Dates no browser calendar can compute (lunisolar Hindu calendar), as
// published for New Delhi by drikpanchang.com. Vesak is observed on different
// days in different countries (in some years a month apart); this table follows
// Buddha Purnima in India. Vesak 2032, which drikpanchang.com does not list yet,
// is the day on whose sunrise in New Delhi the Purnima tithi prevails (full moon
// 25 May 2032, 08:07 IST), the rule its earlier dates follow. Past dates can be
// dropped; extend both tables before they run out: a unit test fails one year
// ahead.
export const DIWALI_DATES = ['2027-10-29', '2028-10-17', '2029-11-05', '2030-10-26', '2031-11-14', '2032-11-02']
export const VESAK_DATES = ['2027-05-20', '2028-05-08', '2029-05-27', '2030-05-17', '2031-05-07', '2032-05-25']

const DAY_MS = 86_400_000

// Calendar days are handled as UTC midnight timestamps, so no daylight saving
// shift can move a day into its neighbour.
function dayStamp(year, month, day) {
  return Date.UTC(year, month - 1, day)
}

function isoDate(stamp) {
  return new Date(stamp).toISOString().slice(0, 10)
}

// Western Easter Sunday, Gauss's algorithm in the form of Meeus/Jones/Butcher.
export function easterSunday(year) {
  const a = year % 19
  const b = Math.floor(year / 100)
  const c = year % 100
  const d = Math.floor(b / 4)
  const e = b % 4
  const f = Math.floor((b + 8) / 25)
  const g = Math.floor((b - f + 1) / 3)
  const h = (19 * a + b - d - g + 15) % 30
  const i = Math.floor(c / 4)
  const k = c % 4
  const l = (32 + 2 * e + 2 * i - h - k) % 7
  const m = Math.floor((a + 11 * h + 22 * l) / 451)
  const month = Math.floor((h + l - 7 * m + 114) / 31)
  const day = ((h + l - 7 * m + 114) % 31) + 1
  return dayStamp(year, month, day)
}

const formatters = new Map()

// The day's month and day in another calendar, or null when the browser does
// not support that calendar (it then silently falls back to Gregorian).
export function calendarDate(calendar, monthStyle, stamp) {
  const key = `${calendar}/${monthStyle}`
  if (!formatters.has(key)) {
    formatters.set(key, new Intl.DateTimeFormat(`en-u-ca-${calendar}`, {
      timeZone: 'UTC',
      month: monthStyle,
      day: 'numeric',
    }))
  }
  const fmt = formatters.get(key)
  if (fmt.resolvedOptions().calendar !== calendar) return null
  const parts = {}
  for (const part of fmt.formatToParts(new Date(stamp))) parts[part.type] = part.value
  return { month: parts.month, day: parts.day }
}

const fixed = (month, day) => (stamp) => {
  const date = new Date(stamp)
  return date.getUTCMonth() + 1 === month && date.getUTCDate() === day
}

const inCalendar = (calendar, monthStyle, month, day) => (stamp) => {
  const date = calendarDate(calendar, monthStyle, stamp)
  return date !== null && date.month === month && date.day === day
}

const listed = (dates) => (stamp) => dates.includes(isoDate(stamp))

const isEasterSunday = (stamp) => easterSunday(new Date(stamp).getUTCFullYear()) === stamp

// In calendar order. Hebrew months are matched by name because their numbering
// shifts in leap years; Islamic and Chinese months by number.
export const HOLIDAYS = [
  { id: 'newYear', symbol: '🎆', isMainDay: fixed(1, 1) },
  { id: 'lunarNewYear', symbol: '🧧', isMainDay: inCalendar('chinese', 'numeric', '1', '1') },
  { id: 'eidAlFitr', symbol: '🌙', isMainDay: inCalendar('islamic-umalqura', 'numeric', '10', '1') },
  { id: 'passover', symbol: '🫓', isMainDay: inCalendar('hebrew', 'long', 'Nisan', '15') },
  { id: 'easter', symbol: '🐣', isMainDay: isEasterSunday },
  { id: 'vesak', symbol: '🪷', isMainDay: listed(VESAK_DATES) },
  { id: 'eidAlAdha', symbol: '🌙', isMainDay: inCalendar('islamic-umalqura', 'numeric', '12', '10') },
  { id: 'roshHashanah', symbol: '🍎', isMainDay: inCalendar('hebrew', 'long', 'Tishri', '1') },
  { id: 'diwali', symbol: '🪔', isMainDay: listed(DIWALI_DATES) },
  { id: 'christmas', symbol: '🎄', isMainDay: fixed(12, 25) },
]

function localDayStamp(now) {
  return dayStamp(now.getFullYear(), now.getMonth() + 1, now.getDate())
}

// How old open bridge server turns today, or null when it is not its birthday.
export function obsAge(now = new Date()) {
  const { year, month, day } = OBS_BIRTHDAY
  const isBirthday = now.getMonth() + 1 === month && now.getDate() === day
  return isBirthday && now.getFullYear() > year ? now.getFullYear() - year : null
}

// The link URLs come from the translation catalogues, which translators edit, so a
// holiday may link only to a Wikipedia article over HTTPS. Returns the URL when it
// is one, otherwise null (the greeting is then shown without a link).
const WIKIPEDIA_ORIGIN = /^https:\/\/[a-z][a-z-]*\.wikipedia\.org$/

export function wikipediaUrl(value) {
  let url
  try {
    url = new URL(value)
  } catch {
    return null
  }
  return WIKIPEDIA_ORIGIN.test(url.origin) && /^\/wiki\/./.test(url.pathname) ? url.href : null
}

// The occasions to greet on the given day, each as { id, symbol, key, count? }
// plus either href (a fixed link) or linkKey (the translation key of a link
// that differs per language, such as a Wikipedia article).
export function currentOccasions(now = new Date()) {
  const occasions = []
  const age = obsAge(now)
  if (age !== null) {
    occasions.push({ id: 'birthday', symbol: '🎂', key: 'occasions.birthday', count: age, href: OBS_BIRTHDAY_URL })
  }
  const today = localDayStamp(now)
  for (const holiday of HOLIDAYS) {
    const near = [today - DAY_MS, today, today + DAY_MS]
    if (near.some((stamp) => holiday.isMainDay(stamp))) {
      occasions.push({
        id: holiday.id,
        symbol: holiday.symbol,
        key: `occasions.${holiday.id}`,
        linkKey: `occasionLinks.${holiday.id}`,
      })
    }
  }
  return occasions
}
