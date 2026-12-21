import { test, expect } from '@playwright/test'
import { randomUUID } from 'crypto'
import { apiPost, apiPut, apiDelete, apiUploadIcon, apiDeleteIcons, getToken } from '../helpers'

/**
 * E2E-Tests für das Energiefluss-Widget.
 *
 * Getestete Szenarien:
 *   1. Widget rendert ohne konfigurierte Knoten → Platzhaltertext sichtbar
 *   2. Werte erscheinen via WebSocket-Push (kW-Formatierung, Anzeigetext)
 *   3. Flussrichtung «Nur zum Haus» → Punkt bewegt sich immer Richtung Zentrum
 *      (keyPoints="0;1"), unabhängig vom Vorzeichen
 *   4. Flussrichtung «Nur vom Haus» → keyPoints="1;0" immer
 *   5. Flussrichtung «Bidirektional» → keyPoints hängt vom Vorzeichen ab
 *   6. Importiertes SVG-Icon wird als <image> gerendert
 *   7. Zweite Wertzeile (#1565) erscheint auf einer öffentlichen Seite und
 *      bleibt mit allen Beschriftungen innerhalb der SVG
 */

// ─── Hilfsfunktionen ────────────────────────────────────────────────────────

async function createDataPoint(nameSuffix: string, unit?: string) {
  return await apiPost('/api/v1/datapoints', {
    name: `E2E-EF-${nameSuffix}-${Date.now()}`,
    data_type: 'FLOAT',
    tags: [],
    ...(unit ? { unit } : {}),
  }) as { id: string }
}

async function createVisuPage() {
  return await apiPost('/api/v1/visu/nodes', {
    name: `E2E-EF-Page-${Date.now()}`,
    type: 'PAGE',
    order: 999,
    access: 'public',
  }) as { id: string }
}

async function pushValue(dpId: string, value: number) {
  await apiPost(`/api/v1/datapoints/${dpId}/value`, { value })
}

interface EntityConfig {
  id: string
  label: string
  icon: string
  color: string
  direction: 'to_house' | 'from_house' | 'bidirectional'
  unit: string
  decimals: number
  invert: boolean
  secondary_dp_id?: string
  secondary_label?: string
  secondary_unit?: string
  secondary_decimals?: number
}

async function buildPage(
  pageId: string,
  widgetId: string,
  entities: EntityConfig[],
) {
  await apiPut(`/api/v1/visu/pages/${pageId}`, {
    grid_cols: 12,
    grid_row_height: 80,
    grid_cell_width: 80,
    background: null,
    widgets: [
      {
        id: widgetId,
        name: 'E2E Energiefluss',
        type: 'Energiefluss',
        datapoint_id: null,
        status_datapoint_id: null,
        x: 0, y: 0, w: 6, h: 5,
        config: { label: 'E2E Test', entities },
      },
    ],
  })
}

// ─── Test 1: Leeres Widget zeigt Platzhalter ─────────────────────────────────

test('Energiefluss: leeres Widget zeigt Platzhaltertext', async ({ page }) => {
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  await buildPage(pageId, widgetId, [])

  try {
    await page.goto(`/visu/${pageId}`)
    await page.waitForLoadState('networkidle')

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    await expect(widget).toBeVisible()
    await expect(widget).toContainText('Keine Energieknoten konfiguriert')
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
  }
})

// ─── Test 2: Werte erscheinen via WebSocket ──────────────────────────────────

test('Energiefluss: Werte erscheinen via WebSocket (inkl. kW-Formatierung)', async ({ page }) => {
  const dp1 = await createDataPoint('pv')
  const dp2 = await createDataPoint('netz')
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  await buildPage(pageId, widgetId, [
    { id: dp1.id, label: 'PV',   icon: '☀️', color: '#facc15',
      direction: 'to_house', unit: 'W', decimals: 1, invert: false },
    { id: dp2.id, label: 'Netz', icon: '⚡', color: '#60a5fa',
      direction: 'bidirectional', unit: 'W', decimals: 1, invert: false },
  ])

  try {
    await page.goto(`/visu/${pageId}`)
    await page.waitForLoadState('networkidle')

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    await expect(widget).toBeVisible()

    // Normaler Wert unter 1000 W
    await pushValue(dp1.id, 450)
    await expect(widget.locator('[data-testid="ef-value-0"]')).toContainText('450', { timeout: 3_000 })

    // Wert ≥ 1000 W → kW-Formatierung
    await pushValue(dp1.id, 3200)
    await expect(widget.locator('[data-testid="ef-value-0"]')).toContainText('kW', { timeout: 3_000 })

    // Zweiter Knoten
    await pushValue(dp2.id, -800)
    await expect(widget.locator('[data-testid="ef-value-1"]')).toContainText('800', { timeout: 3_000 })
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
    await apiDelete(`/api/v1/datapoints/${dp1.id}`)
    await apiDelete(`/api/v1/datapoints/${dp2.id}`)
  }
})

// ─── Test 3–5: Flussrichtung → keyPoints-Attribut ───────────────────────────

test('Energiefluss: to_house → Punkt immer Richtung Haus (keyPoints 0;1)', async ({ page }) => {
  const dp = await createDataPoint('solar')
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  await buildPage(pageId, widgetId, [
    { id: dp.id, label: 'PV', icon: '☀️', color: '#facc15',
      direction: 'to_house', unit: 'W', decimals: 1, invert: false },
  ])

  try {
    await page.goto(`/visu/${pageId}`)
    await page.waitForLoadState('networkidle')

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    const dot = widget.locator('[data-testid="ef-dot-0"]')

    // Positiver Wert → to_house → keyPoints="0;1"
    await pushValue(dp.id, 2000)
    await expect(dot).toBeVisible({ timeout: 3_000 })
    const kpPos = await dot.locator('animateMotion').getAttribute('keyPoints')
    expect(kpPos).toBe('0;1')

    // Negativer Wert → to_house bleibt trotzdem "0;1"
    await pushValue(dp.id, -500)
    // Wert auf aktiv halten (|value| > 1)
    const kpNeg = await dot.locator('animateMotion').getAttribute('keyPoints')
    expect(kpNeg).toBe('0;1')
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
    await apiDelete(`/api/v1/datapoints/${dp.id}`)
  }
})

test('Energiefluss: from_house → Punkt immer vom Haus weg (keyPoints 1;0)', async ({ page }) => {
  const dp = await createDataPoint('wallbox')
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  await buildPage(pageId, widgetId, [
    { id: dp.id, label: 'Wallbox', icon: '🚗', color: '#34d399',
      direction: 'from_house', unit: 'W', decimals: 1, invert: false },
  ])

  try {
    await page.goto(`/visu/${pageId}`)
    await page.waitForLoadState('networkidle')

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    const dot = widget.locator('[data-testid="ef-dot-0"]')

    await pushValue(dp.id, 1100)
    await expect(dot).toBeVisible({ timeout: 3_000 })
    const kp = await dot.locator('animateMotion').getAttribute('keyPoints')
    expect(kp).toBe('1;0')
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
    await apiDelete(`/api/v1/datapoints/${dp.id}`)
  }
})

test('Energiefluss: bidirektional → keyPoints folgt dem Vorzeichen', async ({ page }) => {
  const dp = await createDataPoint('batterie')
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  await buildPage(pageId, widgetId, [
    { id: dp.id, label: 'Batterie', icon: '🔋', color: '#a78bfa',
      direction: 'bidirectional', unit: 'W', decimals: 1, invert: false },
  ])

  try {
    await page.goto(`/visu/${pageId}`)
    await page.waitForLoadState('networkidle')

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    const dot = widget.locator('[data-testid="ef-dot-0"]')

    // Positiv → Energie fliesst zum Haus → "0;1"
    await pushValue(dp.id, 1500)
    await expect(dot).toBeVisible({ timeout: 3_000 })
    const kpPos = await dot.locator('animateMotion').getAttribute('keyPoints')
    expect(kpPos).toBe('0;1')

    // Negativ → Energie fliesst vom Haus → "1;0"
    await pushValue(dp.id, -1500)
    await page.waitForTimeout(500)  // kurz warten bis Vue re-rendert
    const kpNeg = await dot.locator('animateMotion').getAttribute('keyPoints')
    expect(kpNeg).toBe('1;0')
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
    await apiDelete(`/api/v1/datapoints/${dp.id}`)
  }
})

// ─── Test 6: SVG-Icon wird als <image> gerendert ─────────────────────────────

test('Energiefluss: importiertes SVG-Icon wird als <image> im SVG-Canvas gerendert', async ({ page }) => {
  const iconName = `e2e-ef-icon-${Date.now()}`
  const minimalSvg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6"/></svg>'

  await apiUploadIcon(iconName, minimalSvg)

  const dp = await createDataPoint('svgicon')
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  await buildPage(pageId, widgetId, [
    {
      id: dp.id, label: 'SVG-Test', icon: `svg:${iconName}`,
      color: '#60a5fa', direction: 'to_house', unit: 'W', decimals: 1, invert: false,
    },
  ])

  try {
    // The visu frontend uses 'visu_jwt' for icon API calls; inject the admin token
    // so the icon fetch succeeds (the storageState only sets 'access_token').
    const token = await getToken()
    await page.goto(`/visu/${pageId}`)
    await page.evaluate((t) => localStorage.setItem('visu_jwt', t), token)
    await page.reload()
    await page.waitForLoadState('networkidle')

    await pushValue(dp.id, 1000)

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    await expect(widget).toBeVisible()

    // Animated dot appears once value is pushed (triggers active state)
    await expect(widget.locator('[data-testid="ef-dot-0"]')).toBeVisible({ timeout: 3_000 })

    // SVG icon must be rendered as an <image> element, not a <text>
    const svgImage = widget.locator('[data-testid="ef-svgicon-0"]')
    await expect(svgImage).toBeVisible({ timeout: 3_000 })
    await expect(svgImage).toHaveAttribute('href', /^data:image\/svg\+xml;charset=utf-8,/)
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
    await apiDelete(`/api/v1/datapoints/${dp.id}`)
    await apiDeleteIcons([iconName])
  }
})

// ─── Test 7: Zweite Wertzeile bleibt innerhalb der SVG (#1565) ──────────────

test('Energiefluss: zweite Wertzeile erscheint und alle Beschriftungen passen in die SVG', async ({ page }) => {
  const dpNetz = await createDataPoint('netz2')
  const dpBat = await createDataPoint('batterie2')
  const dpSoc = await createDataPoint('soc', '%')
  const dpPv = await createDataPoint('pv2')
  const dpAuto = await createDataPoint('auto2')
  const visuNode = await createVisuPage()
  const pageId = visuNode.id
  const widgetId = randomUUID()

  // Vier Knoten: oben, rechts, unten, links. Die Batterie liegt rechts, wo die
  // Beschriftung nur bis zum Rand der 280er-SVG Platz hat.
  const base = { icon: '⚡', color: '#60a5fa', direction: 'bidirectional' as const, unit: 'W', decimals: 1, invert: false }
  await buildPage(pageId, widgetId, [
    { ...base, id: dpNetz.id, label: 'Netz', secondary_dp_id: dpSoc.id, secondary_label: 'SoC', secondary_decimals: 0 },
    // Lange Bezeichnung wie im Review: ihr Überstand bestimmt den Rahmen und
    // damit den Massstab, der in Chromium ohne geometricPrecision wiederum die
    // Textbreite verändert.
    { ...base, id: dpBat.id, label: 'Batterie', secondary_dp_id: dpSoc.id, secondary_label: 'Ladezustand der Hauptbatterie', secondary_decimals: 0 },
    { ...base, id: dpPv.id, label: 'PV', secondary_dp_id: dpSoc.id, secondary_label: 'SoC', secondary_decimals: 0 },
    { ...base, id: dpAuto.id, label: 'Wallbox', secondary_dp_id: dpSoc.id, secondary_label: 'SoC', secondary_decimals: 0 },
  ])

  try {
    await page.goto(`/visu/${pageId}`)
    await page.waitForLoadState('networkidle')

    const widget = page.locator(`[data-widget-id="${widgetId}"]`)
    await expect(widget).toBeVisible()

    for (const dp of [dpNetz, dpBat, dpPv, dpAuto]) await pushValue(dp.id, -1200)
    await pushValue(dpSoc.id, 78)

    // Die Seite ist öffentlich: das Zweitobjekt muss im Seiten-Scope liegen.
    const secondary = widget.locator('[data-testid="ef-secondary-1"]')
    await expect(secondary).toHaveText(/^Ladezustand der Hauptbatterie 78\s%$/, { timeout: 3_000 })
    await expect(widget.locator('[data-testid="ef-secondary-3"]')).toHaveText(/^SoC 78\s%$/)
    await expect(widget.locator('[data-testid="ef-value-1"]')).toContainText('kW')

    // Jeder Text muss vollständig im sichtbaren Bereich (viewBox) liegen.
    const outside = () => widget.locator('svg').evaluate((svg: SVGSVGElement) => {
      const vb = svg.viewBox.baseVal
      return Array.from(svg.querySelectorAll('text'))
        .map((t) => ({ text: t.textContent ?? '', b: t.getBBox() }))
        .filter(({ b }) => b.x < vb.x || b.y < vb.y
          || b.x + b.width > vb.x + vb.width || b.y + b.height > vb.y + vb.height)
        .map(({ text, b }) => `${text} [${b.x.toFixed(1)}, ${b.y.toFixed(1)}, ${(b.x + b.width).toFixed(1)}, ${(b.y + b.height).toFixed(1)}] outside [${vb.x}, ${vb.y}, ${vb.x + vb.width}, ${vb.y + vb.height}]`)
    })
    await expect.poll(outside, { timeout: 3_000 }).toEqual([])

    // Spät geladene Schrift (Inter mit display=swap): der Text wird breiter,
    // ohne dass sich ein Wert ändert. Ein breiterer Schriftsatz bildet das
    // nach; der Rahmen muss trotzdem nachziehen.
    const before = await widget.locator('svg').getAttribute('viewBox')
    await page.addStyleTag({
      content: `[data-widget-id="${widgetId}"] svg text { font-family: monospace; letter-spacing: 1.5px; }`,
    })
    await expect.poll(() => widget.locator('svg').getAttribute('viewBox'), { timeout: 3_000 }).not.toBe(before)
    await expect.poll(outside, { timeout: 3_000 }).toEqual([])

    // Bei unverändertem Wert muss der Rahmen danach stehen bleiben. Ein
    // pendelnder Rahmen fiele bei einer einzelnen Prüfung nicht auf, wenn sie
    // gerade in eine breite Phase trifft.
    const changes = await widget.locator('svg').evaluate(async (svg: SVGSVGElement) => {
      const frame = () => new Promise((resolve) => requestAnimationFrame(resolve))
      for (let i = 0; i < 10; i++) await frame()
      const seen: string[] = []
      const observer = new MutationObserver(() => seen.push(svg.getAttribute('viewBox') ?? ''))
      observer.observe(svg, { attributes: true, attributeFilter: ['viewBox'] })
      await new Promise((resolve) => setTimeout(resolve, 2_000))
      observer.disconnect()
      return seen
    })
    expect(changes).toEqual([])
    expect(await outside()).toEqual([])
  } finally {
    await apiDelete(`/api/v1/visu/nodes/${pageId}`)
    for (const dp of [dpNetz, dpBat, dpSoc, dpPv, dpAuto]) await apiDelete(`/api/v1/datapoints/${dp.id}`)
  }
})
