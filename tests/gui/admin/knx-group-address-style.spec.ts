/**
 * #1296: a two-level KNX project shows and takes group addresses in its own
 * notation (`1/257`), while OBS stores the internal three-level text (`1/1/1`).
 *
 * The project is derived at test time from the demo project by
 * tests/knxproj_style_variants.py (the same derivation the backend tests use),
 * imported through the Settings page, and then checked in the GA catalog
 * (binding form suggestions), the binding form itself, the datapoint's KNX
 * context and the KNX device view. The binding form part also sets, changes and
 * removes the feedback group address (#1625).
 */
import { execFileSync } from 'child_process'
import * as path from 'path'
import { test, expect } from '@playwright/test'
import { apiDelete, apiGet, apiPost } from '../helpers'

const REPO = path.resolve(__dirname, '..', '..', '..')

// The derivation uses the standard library only, so the runner's python3 is
// enough; the E2E job runs OBS in Docker and has no project venv.
function twoLevelProject(): Buffer {
  return execFileSync(
    'python3',
    ['-c', "import sys; from tests.knxproj_style_variants import knxproj_in_style; sys.stdout.buffer.write(knxproj_in_style('TwoLevel'))"],
    { cwd: REPO, maxBuffer: 64 * 1024 * 1024 },
  )
}

test('zweistufiges KNX-Projekt: Adressen erscheinen und werden angenommen in der Projektschreibweise', async ({ page }) => {
  test.setTimeout(120_000)
  const knx = await apiPost('/api/v1/adapters/instances', {
    name: `E2E-KNX-TwoLevel-${Date.now()}`,
    adapter_type: 'KNX',
    config: {},
    enabled: false,
  }) as { id: string }
  const dp = await apiPost('/api/v1/datapoints', { name: `E2E-DP-TwoLevel-${Date.now()}`, data_type: 'BOOLEAN', tags: [] }) as { id: string }

  try {
    // Import through the GUI
    await page.goto('/settings')
    await page.getByRole('button', { name: 'Datenmanagement' }).click()
    await page.locator('input[accept=".knxproj"]').setInputFiles({
      name: 'zweistufig.knxproj',
      mimeType: 'application/octet-stream',
      buffer: twoLevelProject(),
    })
    await page.locator('#knx-project-import').getByRole('button', { name: 'Importieren' }).click()
    await expect(page.getByText('500 Gruppenadressen importiert')).toBeVisible({ timeout: 60_000 })

    // GA catalog in the binding form: suggestions in two-level notation
    await page.goto(`/datapoints/${dp.id}`)
    await page.click('[data-testid="btn-add-binding"]')
    await page.selectOption('[data-testid="select-adapter-instance"]', knx.id)
    const gaInput = page.locator('#group_address')
    await expect(gaInput).toHaveAttribute('placeholder', 'z.B. 1/515 oder Name suchen …')
    await gaInput.fill('Licht EG Schalten')
    const suggestion = page.locator('li', { hasText: 'Licht EG Schalten' }).first()
    await expect(suggestion).toContainText('1/257')
    await expect(suggestion).not.toContainText('1/1/1')

    // An impossible address is explained in the project's notation, not as a validator dump
    await gaInput.fill('1/5000')
    await page.locator('form button[type="submit"]').click()
    await expect(page.getByText('„1/5000“ ist keine gültige Gruppenadresse. So sieht eine Adresse in diesem Projekt aus: 1/515')).toBeVisible()
    await expect(page.getByText('pydantic')).toHaveCount(0)

    // A two-level address typed by hand is taken and stored internally
    await gaInput.fill('1/258')
    await page.locator('form button[type="submit"]').click()
    await expect(page.locator('[data-testid="datapoint-knx-ga"]').first()).toHaveText('1/258')
    await expect(page.locator('[data-testid="datapoint-knx-context"]')).toContainText('Licht OG Schalten')
    const bindings = await apiGet(`/api/v1/datapoints/${dp.id}/bindings`) as Array<{ config: { group_address: string } }>
    expect(bindings.map(b => b.config.group_address)).toEqual(['1/1/2'])

    // Editing shows the stored address in the project notation again
    await page.locator('div.bg-surface-700', { has: page.locator('[data-testid="datapoint-knx-context"]') }).getByTitle('Bearbeiten').click()
    await expect(gaInput).toHaveValue('1/258')

    // #1625: the feedback address of the same binding — a bad one is marked at its own field
    const openBinding = () => page.locator('div.bg-surface-700', { has: page.locator('[data-testid="datapoint-knx-context"]') }).getByTitle('Bearbeiten').click()
    const submit = page.locator('form button[type="submit"]')
    const shownAddresses = page.locator('[data-testid="datapoint-knx-ga"]')
    const savedConfig = async () => (await apiGet(`/api/v1/datapoints/${dp.id}/bindings`) as Array<{ config: Record<string, unknown> }>)[0].config
    const stateInput = page.getByLabel('Rückmelde-Gruppenadresse')
    const dpt = (await savedConfig()).dpt_id
    expect(dpt).not.toBe('DPT5.001')
    await expect(stateInput).toHaveValue('')
    await stateInput.fill('40/1')
    await submit.click()
    await expect(page.getByText('„40/1“ ist keine gültige Rückmelde-Gruppenadresse.')).toBeVisible()
    await expect(stateInput).toHaveAttribute('aria-invalid', 'true')
    await expect(gaInput).toHaveAttribute('aria-invalid', 'false')

    // Picked from the ETS project: command address and DPT stay, although the catalog DPT differs
    await stateInput.fill('Dimmer Wohnzimmer Wert')
    await page.locator('li', { hasText: 'Dimmer Wohnzimmer Wert' }).first().click()
    await expect(stateInput).toHaveValue('3/257')
    await expect(gaInput).toHaveValue('1/258')
    await submit.click()
    await expect(shownAddresses).toHaveText(['1/258', '3/257'])
    expect(await savedConfig()).toMatchObject({ group_address: '1/1/2', state_group_address: '3/1/1', dpt_id: dpt })

    // Changed by keyboard; tabbing on closes the suggestions of the command address above
    await openBinding()
    await expect(stateInput).toHaveValue('3/257')
    await gaInput.click()
    await expect(page.locator('li', { hasText: 'Licht OG Schalten' })).toBeVisible()
    await gaInput.press('Tab')
    await page.keyboard.press('Tab')
    await expect(stateInput).toBeFocused()
    await expect(page.locator('li', { hasText: 'Licht OG Schalten' })).toHaveCount(0)
    await stateInput.fill('1/259')
    await submit.click()
    await expect(shownAddresses).toHaveText(['1/258', '1/259'])
    expect(await savedConfig()).toMatchObject({ group_address: '1/1/2', state_group_address: '1/1/3', dpt_id: dpt })

    // Emptied: the entry is gone
    await openBinding()
    await expect(stateInput).toHaveValue('1/259')
    await stateInput.fill('')
    await submit.click()
    await expect(shownAddresses).toHaveText(['1/258'])
    expect((await savedConfig()).state_group_address ?? null).toBeNull()
    await openBinding()
    await expect(stateInput).toHaveValue('')

    // KNX device view: the device's linked addresses
    await page.goto('/knx-devices')
    await page.locator('[data-testid="knx-device-row-1.1.5"]').click()
    await expect(page.locator('[data-testid="knx-device-ga"]')).toHaveText(['1/257', '1/258'])
  } finally {
    await apiDelete(`/api/v1/datapoints/${dp.id}`)
    await apiDelete(`/api/v1/adapters/instances/${knx.id}`)
  }
})
