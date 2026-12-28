/**
 * Playwright E2E for sharing HTTP_API profiles (issue #1617).
 *
 * One flow through the real Admin GUI:
 *  1. on instance A, "Profil & Objekte" proposes the profile's objects; create them
 *  2. export the profile: the download is the profile and nothing of the instance
 *  3. on instance B, which has a profile already, import the downloaded file: the preview lists
 *     the capabilities and offers the objects unchosen (an update); choosing both and taking the
 *     profile over creates the same objects there
 *
 * Both instances stay disabled, so no request leaves OBS.
 */

import { readFile } from 'node:fs/promises'
import { test, expect, type Page } from '@playwright/test'
import { apiDelete, apiGet, apiPost } from '../helpers'

type Instance = { id: string }
type InstanceBinding = { binding_id: string; datapoint_id: string; config: { capability: string; params: Record<string, unknown> } }

const PROFILE = {
  schema: 1,
  name: 'E2E Shelly',
  version: '1.0',
  author: 'E2E',
  binding_fields: { relay: { type: 'integer', options: [0, 1], default: 0 } },
  capabilities: {
    power: { kind: 'poll', request: { path: '/rpc/Switch.GetStatus', query: { id: '${binding.relay}' } }, value: 'apower', interval_s: 60, data_type: 'FLOAT', unit: 'W' },
    switch: { kind: 'command', request: { method: 'POST', path: '/rpc/Switch.Set', body: { id: '${binding.relay}', on: '${value}' } } },
  },
  objects: {
    power_1: { capability: 'power', name: 'Leistung Kanal 1', data_type: 'FLOAT', unit: 'W', params: { relay: 0 } },
    switch_1: { capability: 'switch', name: 'Relais Kanal 1', data_type: 'BOOLEAN', params: { relay: 0 } },
  },
}

async function openSharing(page: Page, instanceId: string): Promise<void> {
  await page.goto('/adapters')
  await page.waitForLoadState('networkidle')
  await page.click(`[data-testid="btn-expand-${instanceId}"]`)
  await page.click('[data-testid="btn-http-api-sharing"]')
  await expect(page.locator('[data-testid="http-api-sharing"]')).toBeVisible({ timeout: 5_000 })
}

async function bindingsOf(instanceId: string): Promise<InstanceBinding[]> {
  return await apiGet(`/api/v1/adapters/instances/${instanceId}/bindings`) as InstanceBinding[]
}

function shape(bindings: InstanceBinding[]): string[] {
  return bindings.map(b => `${b.config.capability}:${JSON.stringify(b.config.params)}`).sort()
}

test('HTTP-API: Objekte anlegen, Profil exportieren und auf einer zweiten Instanz importieren', async ({ page }) => {
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  const instances: string[] = []
  const create = async (name: string, profile: unknown) => {
    const created = await apiPost('/api/v1/adapters/instances', {
      adapter_type: 'HTTP_API',
      name,
      config: { base_url: 'https://shelly.example', profile, values: {} },
      enabled: false,
    }) as Instance
    instances.push(created.id)
    return created.id
  }

  try {
    const source = await create(`E2E-HTTP-A-${stamp}`, PROFILE)
    const target = await create(`E2E-HTTP-B-${stamp}`, {
      schema: 1, name: 'Leer', version: '0', capabilities: { x: { kind: 'poll', request: { path: '/x' }, interval_s: 60 } },
    })

    await test.step('Objekte aus dem Profil anlegen', async () => {
      await openSharing(page, source)
      await expect(page.locator('[data-testid="http-api-object-power_1"] input')).toBeChecked()
      await expect(page.locator('[data-testid="http-api-object-switch_1"] input')).toBeChecked()
      await page.click('[data-testid="http-api-objects-create"]')
      await expect(page.locator('[data-testid="http-api-objects-result"]')).toContainText('2 Objekte angelegt.')
      await expect(page.locator('[data-testid="http-api-object-power_1"]')).toContainText('Vorhanden')
      expect(shape(await bindingsOf(source))).toEqual(['power:{"relay":0}', 'switch:{"relay":0}'])
    })

    let exported = ''
    await test.step('Profil exportieren', async () => {
      const [download] = await Promise.all([page.waitForEvent('download'), page.click('[data-testid="http-api-export"]')])
      expect(download.suggestedFilename()).toBe('E2E_Shelly-1.0.json')
      exported = await readFile(await download.path(), 'utf8')
      expect(JSON.parse(exported)).toEqual(PROFILE)
      expect(exported).not.toContain('shelly.example')
    })

    await test.step('Profil auf Instanz B importieren', async () => {
      await openSharing(page, target)
      await page.setInputFiles('[data-testid="http-api-import-file"]', { name: 'profile.json', mimeType: 'application/json', buffer: Buffer.from(exported) })
      const preview = page.locator('[data-testid="http-api-preview"]')
      await expect(preview).toContainText('E2E Shelly')
      await expect(page.locator('[data-testid="http-api-capability-power"]')).toContainText('Neu')
      await expect(page.locator('[data-testid="http-api-capability-x"]')).toContainText('Entfällt')
      // Instance B has a profile already: the import is an update, which offers new objects
      // without choosing them (review #1620). Choose both, so the same objects come about.
      for (const objectId of ['power_1', 'switch_1']) {
        const choice = page.locator(`[data-testid="http-api-preview-object-${objectId}"] input`)
        await expect(choice).not.toBeChecked()
        await choice.check()
      }
      await page.click('[data-testid="http-api-apply"]')
      await expect(page.locator('[data-testid="http-api-apply-result"]')).toContainText('2 Objekte angelegt.')
      await expect(preview).toHaveCount(0)
      expect(shape(await bindingsOf(target))).toEqual(shape(await bindingsOf(source)))
      const stored = await apiGet(`/api/v1/adapters/instances/${target}`) as { config: { profile: { name: string } } }
      expect(stored.config.profile.name).toBe('E2E Shelly')
    })
  } finally {
    for (const id of instances) {
      for (const binding of await bindingsOf(id).catch(() => [])) await apiDelete(`/api/v1/datapoints/${binding.datapoint_id}`).catch(() => {})
      await apiDelete(`/api/v1/adapters/instances/${id}`).catch(() => {})
    }
  }
})
