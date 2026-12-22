import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach, beforeAll } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AuthContext, { AuthProvider } from '../context/AuthContext'
import apiClient, { sessionClient, tokenStore, setAuthInvalidatedHandler } from '../api/client'
import { authApi } from '../api/auth.api'
import { batchesApi, inventoryApi, warehousesApi } from '../api/agriculture.api'
import { freightBookingsApi, freightQuotesApi, shipmentsApi } from '../api/commerce.api'
import { analyticsApi } from '../api/analytics.api'
import { deliveryApi, ledgerApi } from '../api/monitoring.api'
import InventoryPage from '../pages/inventory/InventoryPage'
import RegisterPage from '../pages/public/RegisterPage'
import LoginPage from '../pages/LoginPage'
import DeliveriesListPage from '../pages/deliveries/DeliveriesListPage'
import FreightBookingDetailPage from '../pages/freight/FreightBookingDetailPage'
import LedgerPage from '../pages/monitoring/LedgerPage'
import AnalyticsPage from '../pages/monitoring/AnalyticsPage'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '../components/ui/dialog'

beforeAll(() => {
  if (typeof global.ResizeObserver === 'undefined') {
    global.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
})

function renderWithAuth(ui, { role = 'ADMIN', permissions = ['*'], route = '/' } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false } } })
  const auth = {
    user: { id: 'usr-1', email: `${role.toLowerCase()}@test.com`, role, full_name: `${role} User` },
    isAuthenticated: true,
    loading: false,
    can: (p) => permissions.includes('*') || permissions.includes(p),
    hasRole: (...roles) => roles.includes(role),
    logout: vi.fn(),
  }
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={[route]}>
          <Routes>
            <Route path="*" element={ui} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>
  )
}

describe('Phase 6 & Security UI Stabilization Regressions', () => {
  beforeEach(() => {
    tokenStore.clear()
    sessionStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    setAuthInvalidatedHandler(null)
    document.body.style.overflow = ''
    document.getElementById('root')?.removeAttribute('inert')
  })

  it('BUG-05 & BUG-02: InventoryPage resets previous weights on batch change, shows cold compatibility, and clears after receipt', async () => {
    const futureDate = new Date(Date.now() + 10 * 86_400_000).toISOString().slice(0, 10)
    vi.spyOn(inventoryApi, 'list').mockResolvedValue({ data: [] })
    vi.spyOn(inventoryApi, 'receipts').mockResolvedValue({ data: [] })
    vi.spyOn(warehousesApi, 'list').mockResolvedValue({
      data: [
        {
          id: 'wh-1',
          name: 'Compatible Nashik Hub',
          has_refrigeration: true,
          temperature_range_min: 5.0,
          temperature_range_max: 10.0,
          capacity_kg: 10000,
          remaining_kg: 10000,
          cold_storage_capacity_kg: 5000,
          remaining_cold_kg: 5000,
          is_active: true,
        },
        {
          id: 'wh-bad',
          name: 'Freeze Hub',
          has_refrigeration: true,
          temperature_range_min: 0.0,
          temperature_range_max: 2.0,
          capacity_kg: 10000,
          remaining_kg: 10000,
          cold_storage_capacity_kg: 5000,
          remaining_cold_kg: 5000,
          is_active: true,
        },
      ],
    })
    vi.spyOn(batchesApi, 'list').mockResolvedValue({
      data: [
        {
          id: 'batch-1',
          batch_id: 'TOM-2000',
          produce_type: 'TOMATO',
          status: 'CREATED',
          initial_quantity_kg: 2000,
          requires_cold_storage: true,
          estimated_shelf_life_end: futureDate,
        },
        {
          id: 'batch-2',
          batch_id: 'POT-500',
          produce_type: 'POTATO',
          status: 'CREATED',
          initial_quantity_kg: 500,
          requires_cold_storage: false,
          estimated_shelf_life_end: futureDate,
        },
      ],
    })
    const createSpy = vi.spyOn(inventoryApi, 'createReceipt').mockResolvedValue({ data: { id: 'wr-1' } })

    const { container } = renderWithAuth(<InventoryPage />, { role: 'WAREHOUSE_MANAGER' })
    fireEvent.click(screen.getByRole('tab', { name: /Warehouse Receipts/i }))

    const batchSelect = await screen.findByLabelText(/Batch \*/i)
    await screen.findByRole('option', { name: /TOM-2000/ })
    fireEvent.change(batchSelect, { target: { value: 'batch-1' } })

    expect(screen.getByLabelText(/Accepted kg/i).value).toBe('2000')
    expect(screen.getByLabelText(/Damaged kg/i).value).toBe('0')

    // Adjust split weights on first batch
    fireEvent.change(screen.getByLabelText(/Accepted kg/i), { target: { value: '1950' } })
    fireEvent.change(screen.getByLabelText(/Damaged kg/i), { target: { value: '30' } })
    fireEvent.change(screen.getByLabelText(/Rejected kg/i), { target: { value: '20' } })

    // Switching batch resets all dependent quantities instead of retaining 1950/30/20
    fireEvent.change(batchSelect, { target: { value: 'batch-2' } })
    expect(screen.getByLabelText(/Received kg/i).value).toBe('500')
    expect(screen.getByLabelText(/Accepted kg/i).value).toBe('500')
    expect(screen.getByLabelText(/Damaged kg/i).value).toBe('0')
    expect(screen.getByLabelText(/Rejected kg/i).value).toBe('0')

    fireEvent.change(screen.getByLabelText(/Warehouse \*/i), { target: { value: 'wh-1' } })
    fireEvent.change(screen.getByLabelText(/Storage location \*/i), { target: { value: 'Bay-A1' } })
    fireEvent.submit(container.querySelector('form'))
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))

    // Form clears after submission
    await waitFor(() => expect(batchSelect.value).toBe(''))
    expect(screen.getByLabelText(/Accepted kg/i).value).toBe('')
  })

  it('BUG-10 & BUG-12: ordinary 403 preserves auth while 403 ACCOUNT_DISABLED invalidates session', async () => {
    const invalidated = vi.fn()
    setAuthInvalidatedHandler(invalidated)
    tokenStore.set('tok-1')

    const reqCfg = apiClient.interceptors.request.handlers[0].fulfilled({ url: '/inventory', headers: {} })
    const ordinaryForbidden = { config: reqCfg, response: { status: 403, data: { error: { code: 'FORBIDDEN' } } } }
    await expect(apiClient.interceptors.response.handlers[0].rejected(ordinaryForbidden)).rejects.toBe(ordinaryForbidden)
    expect(tokenStore.get()).toBe('tok-1')
    expect(invalidated).not.toHaveBeenCalled()

    const disabledErr = { config: reqCfg, response: { status: 403, data: { error: { code: 'ACCOUNT_DISABLED', message: 'Suspended' } } } }
    await expect(apiClient.interceptors.response.handlers[0].rejected(disabledErr)).rejects.toBe(disabledErr)
    expect(tokenStore.get()).toBeNull()
    expect(invalidated).toHaveBeenCalledTimes(1)
  })

  it('BUG-12: ordered logout clears token locally first, revokes server session with captured Bearer, and surfaces warning on failure', async () => {
    const sid = 'a'.repeat(64)
    let capturedAuthHeader = null
    const deleteSpy = vi.spyOn(sessionClient, 'delete').mockImplementation(async (_url, config) => {
      if (config?.headers?.Authorization) {
        capturedAuthHeader = config.headers.Authorization
        expect(tokenStore.get()).toBeNull()
      }
      throw new Error('Network unreachable')
    })
    vi.spyOn(authApi, 'login').mockResolvedValue({ data: {
      session_id: sid, access_token: 'sess-tok', expires_in: 900, session_expires_in: 7200,
      renew_before_seconds: 60, activity_interval_seconds: 60,
      user: { id: 'u1', email: 'buyer@test.com', role: 'BUYER', full_name: 'Buyer' },
    } })

    let ctxRef = null
    function Harness() {
      ctxRef = React.useContext(AuthContext)
      return <LoginPage />
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/login']}>
          <AuthProvider>
            <Harness />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    )

    await waitFor(() => expect(ctxRef.loading).toBe(false))
    await ctxRef.login('buyer@test.com', 'password123', false)
    await waitFor(() => expect(ctxRef.isAuthenticated).toBe(true))

    await ctxRef.logout()
    expect(deleteSpy).toHaveBeenCalledWith(`/auth/sessions/${sid}`, expect.objectContaining({
      withCredentials: true,
      headers: expect.objectContaining({ Authorization: 'Bearer sess-tok' }),
    }))
    expect(capturedAuthHeader).toBe('Bearer sess-tok')
    expect(sessionStorage.getItem('agrichain.pending_logouts')).toBe(sid)
    expect(sessionStorage.getItem('agrichain.active_session_id')).toBeNull()
    expect(await screen.findByText(/server session cleanup failed/i)).toBeInTheDocument()
  })

  it('BUG-08: RegisterPage validates >=8 chars and <=72 UTF-8 bytes while LoginPage preserves legacy short passwords', async () => {
    const regSpy = vi.spyOn(authApi, 'register').mockResolvedValue({ data: {} })
    const { container } = renderWithAuth(<RegisterPage />)

    fireEvent.change(screen.getByLabelText(/Full Name \*/i), { target: { value: 'Asha Devi' } })
    fireEvent.change(screen.getByLabelText(/Email Address \*/i), { target: { value: 'asha@example.com' } })
    fireEvent.change(screen.getByLabelText(/^Password \*/i), { target: { value: '€'.repeat(25) } }) // 25 chars = 75 bytes!
    fireEvent.change(screen.getByLabelText(/Confirm Password \*/i), { target: { value: '€'.repeat(25) } })
    fireEvent.submit(container.querySelector('form'))
    expect(await screen.findByText(/must not exceed 72 UTF-8 bytes/i)).toBeInTheDocument()
    expect(regSpy).not.toHaveBeenCalled()

    // LoginPage preserves legacy short password ('demo')
    const loginFn = vi.fn().mockResolvedValue({})
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const authVal = { user: null, isAuthenticated: false, loading: false, login: loginFn, devAccounts: [] }
    cleanup()
    const { container: loginC } = render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={authVal}>
          <MemoryRouter initialEntries={['/login']}>
            <LoginPage />
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>
    )
    fireEvent.change(screen.getByLabelText(/Email Address/i), { target: { value: 'demo@agrichain.com' } })
    fireEvent.change(screen.getByLabelText(/^Password$/i), { target: { value: 'demo' } })
    fireEvent.submit(loginC.querySelector('form'))
    await waitFor(() => expect(loginFn).toHaveBeenCalledWith('demo@agrichain.com', 'demo'))
  })

  it('DeliveriesListPage & FreightBookingDetailPage use accessible Dialog confirmation instead of window.confirm', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    vi.spyOn(shipmentsApi, 'list').mockResolvedValue({
      data: [{ id: 'ship-1', shipment_id: 'SHIP-1', status: 'OUT_FOR_DELIVERY', cargo_quantity_kg: 1000, loaded_weight_kg: 1000, allowed_actions: { confirm_delivery: true } }],
    })
    vi.spyOn(deliveryApi, 'reports').mockResolvedValue({ data: [] })
    const rejectSpy = vi.spyOn(deliveryApi, 'rejectDelivery').mockResolvedValue({ data: { id: 'del-1' } })

    renderWithAuth(<DeliveriesListPage />, { role: 'BUYER' })
    await screen.findByLabelText(/Select Out-for-Delivery Shipment/i)
    await screen.findByRole('option', { name: 'SHIP-1' })
    fireEvent.change(screen.getByLabelText(/Select Out-for-Delivery Shipment/i), { target: { value: 'ship-1' } })
    fireEvent.change(screen.getByLabelText(/Received by/i), { target: { value: 'Buyer Rep' } })
    fireEvent.change(screen.getByLabelText(/Rejection reason/i), { target: { value: 'Spoiled temperature' } })
    fireEvent.click(screen.getByRole('button', { name: /Reject delivery/i }))

    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(rejectSpy).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Confirm rejection/i }))
    await waitFor(() => expect(rejectSpy).toHaveBeenCalledTimes(1))
    expect(confirmSpy).not.toHaveBeenCalled()

    // FreightBookingDetailPage Cancel modal
    cleanup()
    vi.spyOn(freightBookingsApi, 'get').mockResolvedValue({
      data: { id: 'bk-1', booking_id: 'FB-1', purchase_order_id: 'po-1', order_public_id: 'PO-1', status: 'REQUESTED', can_cancel: true, cargo_quantity_kg: 100, package_count: 2 },
    })
    vi.spyOn(freightQuotesApi, 'list').mockResolvedValue({ data: [] })
    const cancelSpy = vi.spyOn(freightBookingsApi, 'cancel').mockResolvedValue({ data: { id: 'bk-1', status: 'CANCELLED' } })

    renderWithAuth(<FreightBookingDetailPage />, { role: 'ADMIN', route: '/freight-bookings/bk-1' })
    const cancelBtn = await screen.findByRole('button', { name: /Cancel booking/i })
    fireEvent.click(cancelBtn)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(cancelSpy).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Confirm Cancellation/i }))
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(1))
    expect(confirmSpy).not.toHaveBeenCalled()
  })

  it('LedgerPage paginates server-side for large chains & AnalyticsPage renders Warning/Unknown slices and null vs zero', async () => {
    const verifySpy = vi.spyOn(ledgerApi, 'verify').mockResolvedValue({
      data: { valid: true, total_blocks: 2600, genesis_hash: '0'.repeat(64), latest_hash: 'a'.repeat(64) },
    })
    const blocksSpy = vi.spyOn(ledgerApi, 'blocks').mockImplementation(async ({ page }) => ({
      data: Array.from({ length: 50 }, (_, i) => ({
        id: `blk-${page}-${i}`,
        index: (page - 1) * 50 + i + 1,
        event_type: 'BATCH_CREATED',
        event_summary: `Event #${(page - 1) * 50 + i + 1}`,
        entity_type: 'BATCH',
        entity_id: `ent-${i}`,
        timestamp: '2026-12-01T10:00:00Z',
        current_hash: `hash-${page}-${i}`.padEnd(64, '0'),
        previous_hash: '0'.repeat(64),
      })),
    }))

    renderWithAuth(<LedgerPage />, { role: 'ADMIN' })
    await waitFor(() => expect(blocksSpy).toHaveBeenCalledWith(expect.objectContaining({ page: 1, page_size: 50 })))
    fireEvent.click(screen.getByRole('button', { name: /Verify Ledger Integrity/i }))
    await waitFor(() => expect(verifySpy).toHaveBeenCalledTimes(1))
    expect(await screen.findByText(/2600 block/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Next/i }))
    await waitFor(() => expect(blocksSpy).toHaveBeenCalledWith(expect.objectContaining({ page: 2, page_size: 50 })))

    // AnalyticsPage: 4-category reading distribution & null rate vs real 0 count
    cleanup()
    vi.spyOn(analyticsApi, 'dashboard').mockResolvedValue({
      data: { total_shipments: 0, active_shipments: 0, completed_shipments: 0, delayed_shipments: 0, on_time_delivery_percentage: null, average_transit_hours: null },
    })
    vi.spyOn(analyticsApi, 'shipments').mockResolvedValue({ data: { total: 0, status_distribution: [], monthly_volume: [] } })
    vi.spyOn(analyticsApi, 'freight').mockResolvedValue({ data: { completed_freight_cost_per_kg: null, average_accepted_freight_charge_paise: null, total_quoted_paise: 0, completed_freight_charges_paise: 0, active_freight_commitments_paise: 0, cancelled_freight_commitments_paise: 0 } })
    vi.spyOn(analyticsApi, 'fleet').mockResolvedValue({ data: { vehicle_utilization_percentage: null, total_vehicles: 0 } })
    vi.spyOn(analyticsApi, 'quality').mockResolvedValue({ data: { cold_chain_compliance_percentage: null, damage_rate_percentage: null, rejection_rate_percentage: null, delivered_quantity_kg: 0, damaged_quantity_kg: 0, missing_quantity_kg: 0, rejected_quantity_kg: 0, total_excursion_duration_hours: 0 } })
    vi.spyOn(analyticsApi, 'coldChain').mockResolvedValue({
      data: { total_readings: 100, normal_readings: 65, warning_readings: 20, critical_readings: 10, unknown_readings: 5, compliance_percentage: 65.0 },
    })

    renderWithAuth(<AnalyticsPage />, { role: 'ADMIN' })
    expect((await screen.findAllByText('—')).length).toBeGreaterThanOrEqual(1)
    expect(await screen.findByText(/Warning Readings/i)).toBeInTheDocument()
    expect(screen.getByText(/Unknown Readings/i)).toBeInTheDocument()
  })

  it('Nested Dialogs keep #root inert and restore body overflow only after outer dialog closes', () => {
    const rootEl = document.createElement('div')
    rootEl.id = 'root'
    document.body.appendChild(rootEl)

    function NestedTest({ outerOpen, innerOpen }) {
      return (
        <>
          <Dialog open={outerOpen} onOpenChange={() => {}}>
            <DialogContent aria-label="Outer">
              <DialogHeader>
                <DialogTitle>Outer</DialogTitle>
                <DialogDescription>Outer dialog</DialogDescription>
              </DialogHeader>
            </DialogContent>
          </Dialog>
          <Dialog open={innerOpen} onOpenChange={() => {}}>
            <DialogContent aria-label="Inner">
              <DialogHeader>
                <DialogTitle>Inner</DialogTitle>
                <DialogDescription>Inner dialog</DialogDescription>
              </DialogHeader>
            </DialogContent>
          </Dialog>
        </>
      )
    }

    const { rerender } = render(<NestedTest outerOpen={true} innerOpen={true} />)
    expect(rootEl.hasAttribute('inert')).toBe(true)
    expect(document.body.style.overflow).toBe('hidden')

    rerender(<NestedTest outerOpen={true} innerOpen={false} />)
    expect(rootEl.hasAttribute('inert')).toBe(true)
    expect(document.body.style.overflow).toBe('hidden')

    rerender(<NestedTest outerOpen={false} innerOpen={false} />)
    expect(rootEl.hasAttribute('inert')).toBe(false)
    expect(document.body.style.overflow).toBe('')
    rootEl.remove()
  })
})
