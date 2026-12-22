import { test, expect } from '@playwright/test'

test.use({ trace: 'off' })
const selector = page => page.evaluate(() => sessionStorage.getItem('agrichain.active_session_id'))

async function login(page, name, password) {
  await page.locator('#login-email').fill(name + '@agrichain.com')
  await page.locator('#login-password').fill(password)
  await page.locator('form button[type=submit]').click()
  await expect(page).toHaveURL(/dashboard/)
}

test('inherited selector, account switch, transient restore failure and user-scoped logout', async ({ context, page }) => {
  await page.goto('/login')
  await login(page, 'farmer1', 'Farmer123!')
  const original = await selector(page)
  const popup = page.waitForEvent('popup')
  // Intentionally retain opener here to exercise browser sessionStorage cloning.
  await page.evaluate(() => { window.open('/dashboard', '_blank') })
  const clone = await popup
  await expect(clone.locator('header')).toContainText('Nashik Farmer')
  expect(await selector(clone)).toBe(original)
  await clone.getByText('Account', { exact: true }).click()
  await clone.getByRole('button', { name: 'Switch account' }).click()
  await login(clone, 'buyer1', 'Buyer123!')
  const buyer = await selector(clone)
  expect(buyer).not.toBe(original)
  await page.reload()
  await expect(page.locator('header')).toContainText('Nashik Farmer')

  const fail = route => route.fulfill({ status: 503 })
  await clone.route('**/restore', fail)
  await clone.reload()
  await expect(clone.getByRole('button', { name: 'Retry now' })).toBeVisible()
  expect(await selector(clone)).toBe(buyer)
  await clone.unroute('**/restore', fail)
  await clone.getByRole('button', { name: 'Retry now' }).click()
  await expect(clone.locator('header')).toContainText('Bengaluru Buyer')

  const second = await context.newPage()
  await second.goto('/login')
  await login(second, 'farmer1', 'Farmer123!')
  expect(await selector(second)).not.toBe(original)
  await second.getByText('Account', { exact: true }).click()
  await second.getByRole('button', { name: 'Sign out everywhere' }).click()
  await expect(second).toHaveURL(/login/)
  await page.reload()
  await expect(page).toHaveURL(/login/)
  await expect(page.getByRole('alert')).toContainText(/revoked/i)
  await clone.reload()
  await expect(clone.locator('header')).toContainText('Bengaluru Buyer')

  await context.setOffline(true)
  await clone.getByRole('button', { name: 'Sign out', exact: true }).click()
  await expect(clone.getByRole('alert')).toContainText('Signed out locally')
  expect(await selector(clone)).toBeNull()
  const deleted = clone.waitForResponse(r => r.request().method() === 'DELETE' && r.url().endsWith(buyer))
  await context.setOffline(false)
  expect((await deleted).ok()).toBeTruthy()
  await clone.reload()
  await expect(clone.locator('#login-email')).toBeVisible()
})
