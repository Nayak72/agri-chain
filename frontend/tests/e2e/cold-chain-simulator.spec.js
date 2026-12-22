import { test, expect } from '@playwright/test'

// Requires running isolated backend + frontend seeded via backend/scripts/seed_demo.py.
// Exercises Cold-Chain Simulator regression coverage Tests A through G end-to-end.

test.use({ trace: 'off' })
test('cold-chain simulator end-to-end stability, playback controls, alerts, and lifecycle (Tests A-G)', async ({ page }) => {
  const stamp = Date.now()
  const pageErrors = []
  const consoleErrors = []
  const apiServerErrors = []

  page.on('pageerror', err => pageErrors.push(err.message))
  page.on('console', msg => {
    if (msg.type() === 'error') {
      consoleErrors.push(msg.text())
    }
  })
  page.on('response', res => {
    if (res.url().includes('/api/') && res.status() >= 500) {
      apiServerErrors.push(`${res.status()} ${res.url()}`)
    }
  })

  async function login(name, password) {
    if (await page.getByRole('button', { name: 'Sign out', exact: true }).count()) {
      await page.getByRole('button', { name: 'Sign out', exact: true }).click()
    } else {
      await page.goto('/login')
    }
    await expect(page).toHaveURL(/\/login/)
    await page.locator('input[type=email]').fill(`${name}@agrichain.com`)
    await page.locator('input[type=password]').fill(password)
    await page.locator('form button[type=submit]').click()
    await expect(page).toHaveURL(/\/dashboard/)
  }

  const nav = async name => page.getByRole('link', { name, exact: true }).first().click()
  const field = name => page.locator(`[name="${name}"]`)
  async function save(button, path) {
    await page.getByRole('button', { name: button, exact: true }).click()
    await expect(page).toHaveURL(path)
  }

  // Helper: create a shipment end-to-end through the React UI
  async function createShipmentFlow({ suffix, qtyKg, packageCount }) {
    await login('farmer1', 'Farmer123!')
    await nav('Farms')
    await page.getByRole('button', { name: 'Register Farm', exact: true }).click()
    for (const [k, v] of Object.entries({ name: `Sim Farm ${suffix}`, city: 'Nashik', state: 'Maharashtra', pincode: '422001' })) {
      await field(k).fill(v)
    }
    await save('Save farm', /farms\/[a-f0-9]+$/)

    await nav('Batches')
    await page.getByRole('button', { name: 'Register Harvest Batch', exact: true }).first().click()
    await field('farm_id').selectOption({ label: `Sim Farm ${suffix} (Nashik, Maharashtra)` })
    await field('produce_type').selectOption('TOMATO')
    await field('initial_quantity_kg').fill(String(qtyKg))
    await save('Generate Batch Record', /batches\/(?!new)[^/]+$/)
    const batchName = await page
      .getByRole('heading', { level: 1, name: decodeURIComponent(new URL(page.url()).pathname.split('/').pop()), exact: true })
      .innerText()

    await login('warehouse1', 'Warehouse123!')
    await nav('Inventory')
    await page.getByRole('tab', { name: 'Warehouse Receipts', exact: true }).click()
    await field('warehouse_id').selectOption(await field('warehouse_id').locator('option').filter({ hasText: 'Nashik Demo Cold Warehouse' }).getAttribute('value'))
    await field('batch_id').selectOption(await field('batch_id').locator('option').filter({ hasText: batchName }).getAttribute('value'))
    await field('accepted_weight_kg').fill(String(qtyKg))
    await field('damaged_weight_kg').fill('0')
    await field('rejected_weight_kg').fill('0')
    await field('storage_location').fill('COLD-SIM-1')
    if (!await page.locator('#receipt-cold-storage').isChecked()) await page.locator('#receipt-cold-storage').check()
    await page.getByRole('button', { name: 'Save receipt', exact: true }).click()
    await expect(page.getByText(`${qtyKg} kg accepted`, { exact: false }).first()).toBeVisible()

    await login('buyer1', 'Buyer123!')
    await nav('Purchase Orders')
    await page.getByRole('button', { name: 'New Purchase Order', exact: true }).first().click()
    await page.getByRole('combobox').selectOption({ label: `${batchName} — TOMATO (Sim Farm ${suffix}, Nashik, Maharashtra)` })
    await field('requested_quantity_kg').fill(String(qtyKg))
    await field('unit_price_inr').fill('30')
    await field('preferred_delivery_date').fill(new Date(Date.now() + 86400000 * 3).toISOString().slice(0, 10))
    await save('Generate Purchase Order', /purchase-orders\/[a-f0-9]+$/)
    const orderName = await page.getByRole('heading', { level: 1, name: /^PO-/ }).innerText()

    await login('farmer1', 'Farmer123!')
    await nav('Purchase Orders')
    await page.getByText(orderName, { exact: true }).click()
    await page.getByRole('button', { name: 'Accept Contract', exact: true }).click()
    await page.getByRole('button', { name: 'Book Freight Transport', exact: true }).click()
    await field('package_count').fill(String(packageCount))
    await page.locator('form button[type=submit]').click()
    await expect(page).toHaveURL(/freight-bookings\/[a-f0-9]+$/)
    const bookingName = await page.getByRole('heading', { level: 1, name: /^FB-/ }).innerText()

    await login('transporter1', 'Transporter123!')
    await nav('Freight Bookings')
    await page.getByText(bookingName, { exact: true }).click()
    await page.getByRole('button', { name: 'Submit Quotation for this Booking', exact: true }).click()
    await field('planned_distance_km').fill('400')
    await field('estimated_transit_hours').fill('10')
    await page.getByRole('button', { name: 'Transmit Quotation Bid', exact: true }).click()
    await expect(page.getByText('Quotation submitted successfully to the freight exchange!')).toBeVisible()

    await login('buyer1', 'Buyer123!')
    await nav('Freight Bookings')
    await page.getByText(bookingName, { exact: true }).click()
    await page.getByRole('button', { name: 'Accept Quotation', exact: true }).click()
    await expect(page.getByText(/^confirmed$/i)).toBeVisible()

    await login('transporter1', 'Transporter123!')
    await nav('Freight Bookings')
    await page.getByText(bookingName, { exact: true }).click()
    await page.getByRole('button', { name: 'Create Shipment', exact: true }).click()
    await field('vehicle_id').selectOption({ index: 1 })
    const driverOption = page.locator('select[name=driver_id] option').filter({ hasText: 'Reefer Driver 1' })
    await field('driver_id').selectOption(await driverOption.getAttribute('value'))
    await save('Confirm Shipment Dispatch', /shipments\/[a-f0-9]+$/)
    const shipmentName = await page.getByRole('heading', { level: 1, name: /^SHIP-/ }).innerText()
    return { shipmentName, bookingName }
  }

  // 1) Create & cancel a historical shipment first (proves active prioritization & clean shipment switching)
  const { shipmentName: shipCancel } = await createShipmentFlow({ suffix: `C-${stamp}`, qtyKg: 100, packageCount: 5 })
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await page.locator('#ship-cancel-reason').fill('Historical monitoring reference cancellation')
  await page.getByRole('button', { name: 'Confirm Cancel', exact: true }).click()
  await expect(page.getByText(/^cancelled$/i).first()).toBeVisible()

  // 2) Create an active IN_TRANSIT shipment for Tests A-G
  const { shipmentName: shipLive, bookingName: liveBooking } = await createShipmentFlow({
    suffix: `L-${stamp}`,
    qtyKg: 500,
    packageCount: 50,
  })
  await page.getByRole('button', { name: 'Log Cargo Loading', exact: true }).first().click()
  await page.getByRole('dialog').locator('input[type=number]').first().fill('500')
  await page.getByRole('button', { name: 'Confirm Loaded', exact: true }).click()
  await page.getByRole('button', { name: 'Dispatch Consignment', exact: true }).click()
  await page.getByRole('button', { name: 'Start Transit', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Mark Arrived at Destination', exact: true })).toBeVisible()

  // --------------------------------------------------------------------------
  // TEST A — Cold-Chain page stability, prioritization & URL non-remounting
  // --------------------------------------------------------------------------
  await login('driver1', 'Driver123!')
  await nav('Cold-Chain')
  await expect(page.getByRole('heading', { name: 'Cold-Chain Monitoring & Telemetry' })).toBeVisible()

  const shipmentSelect = page.getByLabel('Select Active Shipment:')
  await expect(shipmentSelect.locator('option:checked')).toHaveText(`${shipLive} — IN_TRANSIT`)
  await expect(page.getByRole('button', { name: 'Start manual simulation', exact: true })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Start automatic simulation', exact: true })).toBeEnabled()

  // Verify broken images = 0 and RouteTransition .route-enter does NOT remount when switching shipments
  const brokenImages = await page.evaluate(() =>
    Array.from(document.images).filter(img => !img.complete || img.naturalWidth === 0).length
  )
  expect(brokenImages).toBe(0)

  const routeEnterHandle = await page.locator('.route-enter').elementHandle()
  await shipmentSelect.selectOption({ label: `${shipCancel} — CANCELLED` })
  await expect(page.getByText('Monitoring only', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Start manual simulation', exact: true })).toBeDisabled()
  const sameDomNode = await page.evaluate(el => document.querySelector('.route-enter') === el, routeEnterHandle)
  expect(sameDomNode).toBe(true)

  // Switch back to IN_TRANSIT shipment (same DOM node still preserved)
  await shipmentSelect.selectOption({ label: `${shipLive} — IN_TRANSIT` })
  await expect(page.getByRole('button', { name: 'Start manual simulation', exact: true })).toBeEnabled()
  expect(await page.evaluate(el => document.querySelector('.route-enter') === el, routeEnterHandle)).toBe(true)

  // Verify shipment selector and metadata row never overlap across viewports
  for (const vp of [
    { width: 1440, height: 1000 },
    { width: 1280, height: 800 },
    { width: 1024, height: 768 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(vp)
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    if (vp.width === 1280 && process.env.SAVE_LAYOUT_SHOT) {
      await page.screenshot({ path: process.env.SAVE_LAYOUT_SHOT })
    }
    const layoutCheck = await page.evaluate((viewportWidth) => {
      const sel = document.getElementById('cold-chain-shipment-select')
      const section = sel?.closest('section')
      const meta = section?.querySelector('a[href^="/shipments/"]')?.parentElement
      if (!sel || !meta || sel.parentElement === meta) {
        return { viewportWidth, error: 'missing-elements' }
      }
      const a = sel.getBoundingClientRect()
      const b = meta.getBoundingClientRect()
      const disjoint = a.right <= b.left + 1 || b.right <= a.left + 1 || a.bottom <= b.top + 1 || b.bottom <= a.top + 1
      const offending = Array.from(document.querySelectorAll('body *'))
        .filter(el => !el.closest('.app-ambient'))
        .map(el => {
          const r = el.getBoundingClientRect()
          return r.right > document.documentElement.clientWidth + 1 ? `${el.tagName}.${String(el.className).slice(0, 40)}:${Math.round(r.right)}` : null
        })
        .filter(Boolean)
        .slice(0, 5)
      return {
        viewportWidth,
        disjoint,
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        offending,
      }
    }, vp.width)
    expect(layoutCheck.clientWidth).toBeGreaterThan(0)
    expect(layoutCheck.clientWidth).toBeLessThanOrEqual(vp.width)
    expect(layoutCheck).toEqual({
      viewportWidth: vp.width,
      disjoint: true,
      scrollWidth: layoutCheck.clientWidth,
      clientWidth: layoutCheck.clientWidth,
      offending: [],
    })
  }
  await page.setViewportSize({ width: 1440, height: 1000 })

  // --------------------------------------------------------------------------
  // TEST B — Manual session lifecycle (NORMAL at 1x)
  // --------------------------------------------------------------------------
  const scenarioSelect = page.getByLabel('Simulation Scenario Profile')
  const speedSelect = page.getByLabel('Playback speed')
  await scenarioSelect.selectOption('NORMAL')
  await speedSelect.selectOption('1')

  const startManualRes = page.waitForResponse(r => r.url().includes('/simulation/sessions') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Start manual simulation', exact: true }).click()
  expect((await startManualRes).ok()).toBeTruthy()
  await expect(page.getByText('Running — Manual')).toBeVisible()
  await expect(scenarioSelect).toBeDisabled()
  await expect(speedSelect).toBeDisabled()

  for (let i = 0; i < 5; i += 1) {
    const stepRes = page.waitForResponse(r => r.url().includes('/next-reading') && r.request().method() === 'POST')
    await page.getByRole('button', { name: 'Simulate reading', exact: true }).click()
    expect((await stepRes).ok()).toBeTruthy()
  }
  await expect(page.getByText(/Sequence:\s*5\s*readings/i)).toBeVisible()
  await expect(page.getByText(/^0 incidents recorded$/)).toBeVisible()

  const stopNormalRes = page.waitForResponse(r => r.url().includes('/stop') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  expect((await stopNormalRes).ok()).toBeTruthy()
  await expect(page.getByRole('button', { name: 'Start manual simulation', exact: true })).toBeVisible()

  // --------------------------------------------------------------------------
  // TEST C — TEMP_EXCURSION escalation (WARNING at 4th -> CRITICAL at 5th), Ack & Resolve
  // --------------------------------------------------------------------------
  await scenarioSelect.selectOption('TEMP_EXCURSION')
  await speedSelect.selectOption('60')
  const startExcRes = page.waitForResponse(r => r.url().includes('/simulation/sessions') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Start manual simulation', exact: true }).click()
  expect((await startExcRes).ok()).toBeTruthy()

  for (let i = 0; i < 5; i += 1) {
    const stepRes = page.waitForResponse(r => r.url().includes('/next-reading') && r.request().method() === 'POST')
    await page.getByRole('button', { name: 'Simulate reading', exact: true }).click()
    expect((await stepRes).ok()).toBeTruthy()
    if (i === 3) {
      await expect(page.getByRole('cell', { name: 'WARNING', exact: true }).first()).toBeVisible()
    }
  }
  await expect(page.getByRole('cell', { name: 'CRITICAL', exact: true }).first()).toBeVisible()
  await expect(page.getByRole('cell', { name: 'WARNING', exact: true })).toHaveCount(0)

  const ackRes = page.waitForResponse(r => r.url().includes('/acknowledge') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Acknowledge', exact: true }).first().click()
  expect((await ackRes).ok()).toBeTruthy()
  await expect(page.getByText(/Ack:/i).first()).toBeVisible()
  await expect(page.getByText('ACTIVE', { exact: true }).first()).toBeVisible()

  await page.getByRole('button', { name: 'Resolve', exact: true }).first().click()
  await page.getByRole('dialog').locator('textarea').fill('Setpoint recalibrated to 10C after excursion inspection.')
  const resAlertRes = page.waitForResponse(r => r.url().includes('/resolve') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Confirm Action', exact: true }).click()
  expect((await resAlertRes).ok()).toBeTruthy()
  await page.getByLabel('Alert history').selectOption('RESOLVED')
  await expect(page.getByText('RESOLVED', { exact: true }).first()).toBeVisible()

  const stopExcRes = page.waitForResponse(r => r.url().includes('/stop') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  expect((await stopExcRes).ok()).toBeTruthy()

  // --------------------------------------------------------------------------
  // TEST D — Start automatic simulation, ticks advance, Pause halts, Resume continues, Stop
  // --------------------------------------------------------------------------
  await scenarioSelect.selectOption('NORMAL')
  await speedSelect.selectOption('60')
  const startAutoRes = page.waitForResponse(r => r.url().includes('/simulation/sessions') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Start automatic simulation', exact: true }).click()
  expect((await startAutoRes).ok()).toBeTruthy()
  await expect(page.getByText('Running — Automatic')).toBeVisible()

  const readSessionSequence = async () => {
    const text = await page.getByText(/Sequence:\s*\d+\s*readings/i).first().innerText()
    const match = text.match(/(\d+)/)
    return match ? Number(match[1]) : 0
  }

  // Wait for worker ticks (60x -> 1s simulated interval) and UI poll to show >= 2 readings on session
  await expect.poll(readSessionSequence, { timeout: 15000 }).toBeGreaterThanOrEqual(2)

  const pauseAutoRes = page.waitForResponse(r => r.url().includes('/pause') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Pause', exact: true }).click()
  expect((await pauseAutoRes).ok()).toBeTruthy()
  await expect(page.getByText('Paused', { exact: true }).first()).toBeVisible()

  const readingsWhilePaused = await readSessionSequence()
  await page.waitForTimeout(3000)
  const readingsAfterPauseWait = await readSessionSequence()
  expect(readingsAfterPauseWait).toBe(readingsWhilePaused)

  const resumeAutoRes = page.waitForResponse(r => r.url().includes('/resume') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Resume', exact: true }).click()
  expect((await resumeAutoRes).ok()).toBeTruthy()

  await expect.poll(readSessionSequence, { timeout: 15000 }).toBeGreaterThan(readingsAfterPauseWait)

  const stopAutoRes = page.waitForResponse(r => r.url().includes('/stop') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  expect((await stopAutoRes).ok()).toBeTruthy()

  // --------------------------------------------------------------------------
  // TEST E — Navigation & session restore + cross-shipment isolation
  // --------------------------------------------------------------------------
  await scenarioSelect.selectOption('TEMP_EXCURSION')
  await speedSelect.selectOption('60')
  await page.getByRole('button', { name: 'Start manual simulation', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Pause', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Pause', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeVisible()

  await nav('Shipments')
  await expect(page).toHaveURL(/\/shipments/)
  await nav('Cold-Chain')
  await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeVisible()
  await expect(scenarioSelect).toHaveValue('TEMP_EXCURSION')
  await expect(speedSelect).toHaveValue('60')

  // Switch to historical shipCancel -> verifies no readings leaked from shipLive
  await shipmentSelect.selectOption({ label: `${shipCancel} — CANCELLED` })
  await expect(page.getByText('Monitoring only', { exact: true })).toBeVisible()
  await expect(page.getByText('No readings generated yet for this shipment')).toBeVisible()

  // Switch back to shipLive & stop paused session cleanly before Test F
  await shipmentSelect.selectOption({ label: `${shipLive} — IN_TRANSIT` })
  await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Start manual simulation', exact: true })).toBeVisible()

  // --------------------------------------------------------------------------
  // TEST F — Remaining 5 scenarios (including TRANSIT_DELAY SIMULATED DELAY)
  // --------------------------------------------------------------------------
  await scenarioSelect.selectOption('TRANSIT_DELAY')
  await page.getByRole('button', { name: 'Start manual simulation', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Simulate reading', exact: true })).toBeEnabled()
  const delayReadRes = page.waitForResponse(r => r.url().includes('/next-reading') && r.request().method() === 'POST')
  await page.getByRole('button', { name: 'Simulate reading', exact: true }).click()
  expect((await delayReadRes).ok()).toBeTruthy()
  await expect(page.getByText('SIMULATED DELAY', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Start manual simulation', exact: true })).toBeVisible()

  for (const sc of ['HUMIDITY_EXCURSION', 'DOOR_OPEN_EVENT', 'REFRIGERATION_FAILURE', 'RECOVERY_AFTER_EXCURSION']) {
    await scenarioSelect.selectOption(sc)
    await page.getByRole('button', { name: 'Start manual simulation', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
    const stepCount = sc === 'RECOVERY_AFTER_EXCURSION' ? 1 : 3
    for (let s = 0; s < stepCount; s += 1) {
      const rRes = page.waitForResponse(r => r.url().includes('/next-reading') && r.request().method() === 'POST')
      await page.getByRole('button', { name: 'Simulate reading', exact: true }).click()
      expect((await rRes).ok()).toBeTruthy()
    }
    const stopScRes = page.waitForResponse(r => r.url().includes('/stop') && r.request().method() === 'POST')
    await page.getByRole('button', { name: 'Stop', exact: true }).click()
    expect((await stopScRes).ok()).toBeTruthy()
  }

  // Leave an active session running so Test G proves arrival stops it automatically
  await scenarioSelect.selectOption('TEMP_EXCURSION')
  await page.getByRole('button', { name: 'Start automatic simulation', exact: true }).click()
  await expect(page.getByText('Running — Automatic')).toBeVisible()

  // --------------------------------------------------------------------------
  // TEST G — Arrival stops simulation automatically, buyer full delivery, assets freed, ledger valid
  // --------------------------------------------------------------------------
  await login('transporter1', 'Transporter123!')
  await nav('Shipments')
  await expect(page).toHaveURL(/\/shipments/)
  await page.getByText(shipLive, { exact: true }).first().click()
  await page.getByRole('button', { name: 'Mark Arrived at Destination', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Set Out for Delivery', exact: true })).toBeVisible()

  // Confirm Cold-Chain page now shows ARRIVED_AT_DESTINATION, Session stopped, and preserves historical telemetry
  await nav('Cold-Chain')
  await shipmentSelect.selectOption({ label: `${shipLive} — ARRIVED_AT_DESTINATION` })
  await expect(page.getByText('Monitoring only', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Pause', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Stop', exact: true })).toHaveCount(0)
  await expect(page.getByText('Session stopped', { exact: true })).toBeVisible()
  await expect(page.getByText(/^0 incidents recorded$/)).toHaveCount(0)

  // Complete Out for Delivery -> Buyer full delivery (frees VEH-DEMO-1 & DRV-DEMO-1)
  await nav('Shipments')
  await expect(page).toHaveURL(/\/shipments/)
  await page.getByText(shipLive, { exact: true }).first().click()
  await page.getByRole('button', { name: 'Set Out for Delivery', exact: true }).click()
  await expect(page.getByText('Awaiting delivery inspection by the buyer.')).toBeVisible()

  await login('buyer1', 'Buyer123!')
  // Verify buyer on Cold-Chain has read-only telemetry with zero simulation controls
  await nav('Cold-Chain')
  await shipmentSelect.selectOption({ label: `${shipLive} — OUT_FOR_DELIVERY` })
  await expect(page.getByRole('button', { name: 'Start manual simulation' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Simulate reading' })).toHaveCount(0)

  await nav('Shipments')
  await expect(page).toHaveURL(/\/shipments/)
  await page.getByText(shipLive, { exact: true }).first().click()
  await page.getByRole('button', { name: 'Record Delivery Inspection' }).click()
  await page.getByLabel('Delivered kg', { exact: true }).fill('500')
  await page.getByLabel('Damaged kg', { exact: true }).fill('0')
  await page.getByLabel('Missing kg', { exact: true }).fill('0')
  const inspection = page.getByRole('checkbox', { name: /I reviewed the .* unresolved cold-chain alerts/ })
  if (await inspection.isVisible()) await inspection.check()
  await page.getByRole('button', { name: 'Confirm delivery', exact: true }).click()
  await expect(page.getByRole('link', { name: /^DR-/ }).first()).toBeVisible()

  await nav('Freight Bookings')
  await page.getByText(liveBooking, { exact: true }).click()
  await expect(page.getByText(/^completed$/i).first()).toBeVisible()

  await login('admin', 'Admin123!')
  await nav('Ledger')
  await page.getByRole('button', { name: 'Verify Ledger Integrity', exact: true }).click()
  await expect(page.getByText(/Chain.*Valid|Integrity.*Verified|Verification.*Passed/i).first()).toBeVisible()

  expect(pageErrors).toEqual([])
  expect(consoleErrors).toEqual([])
  expect(apiServerErrors).toEqual([])
})
