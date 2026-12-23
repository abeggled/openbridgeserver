import { describe, it, expect, vi, afterEach } from 'vitest'
import {
  DIWALI_DATES,
  HOLIDAYS,
  OBS_BIRTHDAY,
  OBS_BIRTHDAY_URL,
  VESAK_DATES,
  calendarDate,
  currentOccasions,
  easterSunday,
  obsAge,
  wikipediaUrl,
} from '@/utils/occasions'

// Local noon, so the tests do not depend on the runner's timezone.
const day = (iso) => {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, m - 1, d, 12)
}
const ids = (iso) => currentOccasions(day(iso)).map((o) => o.id)
const shift = (iso, days) => {
  const date = day(iso)
  date.setDate(date.getDate() + days)
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

// Main dates for 2026–2031 (Diwali and Vesak: as far as their tables reach),
// checked against published calendars.
const MAIN_DATES = {
  newYear: ['2026-01-01', '2027-01-01', '2028-01-01', '2029-01-01', '2030-01-01', '2031-01-01'],
  lunarNewYear: ['2026-02-17', '2027-02-07', '2028-01-26', '2029-02-13', '2030-02-02', '2031-01-23'],
  eidAlFitr: ['2026-03-20', '2027-03-09', '2028-02-26', '2029-02-14', '2030-02-04', '2031-01-24'],
  passover: ['2026-04-02', '2027-04-22', '2028-04-11', '2029-03-31', '2030-04-18', '2031-04-08'],
  easter: ['2026-04-05', '2027-03-28', '2028-04-16', '2029-04-01', '2030-04-21', '2031-04-13'],
  vesak: VESAK_DATES,
  eidAlAdha: ['2026-05-27', '2027-05-16', '2028-05-05', '2029-04-24', '2030-04-13', '2031-04-02'],
  roshHashanah: ['2026-09-12', '2027-10-02', '2028-09-21', '2029-09-10', '2030-09-28', '2031-09-18'],
  diwali: DIWALI_DATES,
  christmas: ['2026-12-25', '2027-12-25', '2028-12-25', '2029-12-25', '2030-12-25', '2031-12-25'],
}

afterEach(() => {
  vi.useRealTimers()
})

describe('easterSunday', () => {
  it.each([
    [2024, '2024-03-31'],
    [2025, '2025-04-20'],
    [2026, '2026-04-05'],
    [2038, '2038-04-25'],
    [2285, '2285-03-22'],
  ])('computes Easter %i', (year, iso) => {
    expect(new Date(easterSunday(year)).toISOString().slice(0, 10)).toBe(iso)
  })
})

describe('holidays', () => {
  it('covers every holiday with known main dates', () => {
    expect(Object.keys(MAIN_DATES)).toEqual(HOLIDAYS.map((h) => h.id))
  })

  describe.each(Object.entries(MAIN_DATES))('%s', (id, dates) => {
    it.each(dates)('is greeted from the day before to the day after %s', (iso) => {
      expect(ids(shift(iso, -1))).toContain(id)
      expect(ids(iso)).toContain(id)
      expect(ids(shift(iso, 1))).toContain(id)
    })

    it.each(dates)('is not greeted two days around %s', (iso) => {
      expect(ids(shift(iso, -2))).not.toContain(id)
      expect(ids(shift(iso, 2))).not.toContain(id)
    })
  })

  it('greets New Year across the turn of the year', () => {
    expect(ids('2026-12-31')).toEqual(['newYear'])
    expect(ids('2027-01-02')).toEqual(['newYear'])
  })

  it('returns translation keys and symbols', () => {
    expect(currentOccasions(day('2026-12-25'))).toEqual([
      { id: 'christmas', symbol: '🎄', key: 'occasions.christmas', linkKey: 'occasionLinks.christmas' },
    ])
  })

  it('greets nothing on an ordinary day', () => {
    expect(currentOccasions(day('2026-07-15'))).toEqual([])
  })

  it('uses the current day when called without a date', () => {
    vi.useFakeTimers()
    vi.setSystemTime(day('2027-12-24'))
    expect(currentOccasions().map((o) => o.id)).toEqual(['christmas'])
  })

  it('keeps the date tables at least a year ahead of today', () => {
    const nextYear = String(new Date().getFullYear() + 1)
    expect(DIWALI_DATES.some((iso) => iso.startsWith(nextYear))).toBe(true)
    expect(VESAK_DATES.some((iso) => iso.startsWith(nextYear))).toBe(true)
  })
})

describe('calendarDate', () => {
  it('reads the day in another calendar', () => {
    expect(calendarDate('hebrew', 'long', Date.UTC(2026, 8, 12))).toEqual({ month: 'Tishri', day: '1' })
    // second call is served from the formatter cache
    expect(calendarDate('hebrew', 'long', Date.UTC(2026, 3, 2))).toEqual({ month: 'Nisan', day: '15' })
  })
})

describe('without browser support for a calendar', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.resetModules()
  })

  it('skips the holidays of that calendar', async () => {
    vi.resetModules()
    const Real = Intl.DateTimeFormat
    vi.spyOn(Intl, 'DateTimeFormat').mockImplementation(function (locale, options) {
      const fmt = new Real(locale, options)
      if (!String(locale).includes('islamic')) return fmt
      return {
        resolvedOptions: () => ({ ...fmt.resolvedOptions(), calendar: 'gregory' }),
        formatToParts: (d) => fmt.formatToParts(d),
      }
    })
    const fresh = await import('@/utils/occasions')
    expect(fresh.calendarDate('islamic-umalqura', 'numeric', Date.UTC(2026, 2, 20))).toBeNull()
    expect(fresh.currentOccasions(day('2026-03-20')).map((o) => o.id)).toEqual([])
    expect(fresh.currentOccasions(day('2026-04-02')).map((o) => o.id)).toEqual(['passover'])
  })
})

describe('obsAge', () => {
  it('starts in 2026', () => {
    expect(OBS_BIRTHDAY).toEqual({ year: 2026, month: 3, day: 26 })
  })

  it('returns the age on the birthday', () => {
    expect(obsAge(day('2027-03-26'))).toBe(1)
    expect(obsAge(day('2031-03-26'))).toBe(5)
  })

  it('returns null on the release day itself', () => {
    expect(obsAge(day('2026-03-26'))).toBeNull()
  })

  it('returns null on other days', () => {
    expect(obsAge(day('2027-03-25'))).toBeNull()
    expect(obsAge(day('2027-04-26'))).toBeNull()
  })

  it('uses the current day when called without a date', () => {
    vi.useFakeTimers()
    vi.setSystemTime(day('2028-03-26'))
    expect(obsAge()).toBe(2)
  })

  it('puts the birthday first, with the age as count', () => {
    expect(currentOccasions(day('2027-03-26'))).toEqual([
      { id: 'birthday', symbol: '🎂', key: 'occasions.birthday', count: 1, href: OBS_BIRTHDAY_URL },
    ])
  })
})

describe('wikipediaUrl', () => {
  it.each([
    'https://de.wikipedia.org/wiki/Weihnachten',
    'https://en.wikipedia.org/wiki/New_Year%27s_Day',
    'https://zh-yue.wikipedia.org/wiki/%E8%81%96%E8%AA%95',
  ])('accepts the Wikipedia article %s', (url) => {
    expect(wikipediaUrl(url)).toBe(url)
  })

  it.each([
    ['plain HTTP', 'http://de.wikipedia.org/wiki/Weihnachten'],
    ['another host', 'https://evil.example/wiki/Weihnachten'],
    ['a look-alike host', 'https://de.wikipedia.org.evil.example/wiki/Weihnachten'],
    ['a deeper subdomain', 'https://evil.de.wikipedia.org/wiki/Weihnachten'],
    ['a non-default port', 'https://de.wikipedia.org:8443/wiki/Weihnachten'],
    ['a javascript URL', 'javascript:alert(1)'],
    ['a path outside /wiki/', 'https://de.wikipedia.org/w/index.php?title=Weihnachten'],
    ['an empty article', 'https://de.wikipedia.org/wiki/'],
    ['a missing translation key', 'occasionLinks.christmas'],
  ])('rejects %s', (_, url) => {
    expect(wikipediaUrl(url)).toBeNull()
  })
})
