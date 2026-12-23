import { describe, it, expect, vi, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import OccasionGreeting from '@/components/ui/OccasionGreeting.vue'
import { HOLIDAYS, OBS_BIRTHDAY_URL, wikipediaUrl } from '@/utils/occasions'
import de from '@/locales/de.json'
import en from '@/locales/en.json'

function mountOn(year, month, day) {
  vi.useFakeTimers()
  vi.setSystemTime(new Date(year, month - 1, day, 12))
  return mount(OccasionGreeting)
}

afterEach(() => {
  vi.useRealTimers()
})

describe('OccasionGreeting', () => {
  it('renders nothing on an ordinary day', () => {
    const wrapper = mountOn(2026, 7, 15)
    expect(wrapper.find('[data-testid="occasion-greeting"]').exists()).toBe(false)
  })

  it('greets a holiday with its symbol', () => {
    const wrapper = mountOn(2026, 12, 25)
    const item = wrapper.find('[data-occasion="christmas"]')
    expect(item.text()).toBe('🎄 Frohe Weihnachten!')
    expect(item.find('[aria-hidden="true"]').text()).toBe('🎄')
  })

  it('congratulates on the birthday with the age', () => {
    expect(mountOn(2027, 3, 26).text()).toContain('Heute wird open bridge server 1 Jahr alt!')
    expect(mountOn(2028, 3, 26).text()).toContain('Heute wird open bridge server 2 Jahre alt!')
  })

  it('links a holiday to its Wikipedia article in a new tab', () => {
    const link = mountOn(2026, 12, 25).find('a[data-occasion="christmas"]')
    expect(link.attributes('href')).toBe('https://de.wikipedia.org/wiki/Weihnachten')
    expect(link.attributes('target')).toBe('_blank')
    expect(link.attributes('rel')).toBe('noopener noreferrer')
  })

  it('links the birthday to the project page', () => {
    const link = mountOn(2027, 3, 26).find('a[data-occasion="birthday"]')
    expect(link.attributes('href')).toBe(OBS_BIRTHDAY_URL)
    expect(OBS_BIRTHDAY_URL).toBe('https://www.open-bridge.io/birthday')
  })
})

describe('a holiday link that is no Wikipedia article', () => {
  afterEach(() => {
    vi.doUnmock('@/utils/occasions')
    vi.resetModules()
  })

  it('shows the greeting as plain text', async () => {
    vi.resetModules()
    vi.doMock('@/utils/occasions', async (importOriginal) => ({
      ...(await importOriginal()),
      currentOccasions: () => [
        { id: 'christmas', symbol: '🎄', key: 'occasions.christmas', linkKey: 'occasionLinks.unknown' },
      ],
    }))
    const { default: Greeting } = await import('@/components/ui/OccasionGreeting.vue')
    const item = mount(Greeting).find('[data-occasion="christmas"]')
    expect(item.element.tagName).toBe('SPAN')
    expect(item.attributes('href')).toBeUndefined()
    expect(item.attributes('target')).toBeUndefined()
    expect(item.text()).toBe('🎄 Frohe Weihnachten!')
  })
})

const catalogues = import.meta.glob('@/locales/*.json', { eager: true, import: 'default' })

describe('occasion links', () => {
  it.each([['de', de], ['en', en]])('has a Wikipedia link for every holiday in %s', (lang, messages) => {
    expect(Object.keys(messages.occasionLinks)).toEqual(HOLIDAYS.map((h) => h.id))
    for (const url of Object.values(messages.occasionLinks)) {
      expect(url).toMatch(new RegExp(`^https://${lang}\\.wikipedia\\.org/wiki/`))
    }
  })

  it.each(Object.entries(catalogues))('links only holidays to Wikipedia articles in %s', (_, messages) => {
    const ids = HOLIDAYS.map((h) => h.id)
    for (const [id, url] of Object.entries(messages.occasionLinks ?? {})) {
      expect(ids).toContain(id)
      expect(wikipediaUrl(url)).toBe(url)
    }
  })
})
