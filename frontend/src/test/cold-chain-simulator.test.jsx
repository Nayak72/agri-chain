import React, { useEffect } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach, beforeAll } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, act } from '@testing-library/react'
import { MemoryRouter, Routes, Route, useNavigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AuthContext from '../context/AuthContext'
import AppShell from '../components/layout/AppShell'
import ColdChainPage from '../pages/monitoring/ColdChainPage'
import { sensorsApi } from '../api/monitoring.api'
import { shipmentsApi, freightBookingsApi } from '../api/commerce.api'
import { batchesApi } from '../api/agriculture.api'
import { systemApi } from '../api/system.api'
import { listRecords } from '../api/pagination'
import apiClient from '../api/client'
import { validNumber, normalizeReadings, buildChartData } from '../utils/telemetry'

beforeAll(() => {
  if (typeof global.ResizeObserver === 'undefined') {
    global.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
})

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const DRIVER_PERMS = [
  'page:dashboard',
  'page:shipments',
  'page:cold-chain',
  'page:deliveries',
  'page:ledger',
  'sensors:simulate',
  'alerts:acknowledge',
  'alerts:resolve',
]

const BUYER_PERMS = [
  'page:dashboard',
  'page:shipments',
  'page:cold-chain',
  'page:deliveries',
  'page:ledger',
]

function makeAuth({ role = 'DRIVER', permissions = DRIVER_PERMS, id = 'usr-1' } = {}) {
  return {
    user: { id, email: `${role.toLowerCase()}@agrichain.com`, role, full_name: `${role} User`, permissions },
    isAuthenticated: true,
    loading: false,
    can: (perm) => permissions.includes(perm),
    hasRole: (...roles) => roles.includes(role),
    logout: vi.fn(),
  }
}

function renderShell({
  initialEntries = ['/cold-chain'],
  auth = makeAuth(),
  strictMode = false,
  extraRoutes = null,
} = {}) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, retryDelay: 0, gcTime: 0 },
      mutations: { retry: false },
    },
  })

  function DashboardStub() {
    const navigate = useNavigate()
    return (
      <div>
        <h1>Dashboard Home</h1>
        <button type="button" onClick={() => navigate('/cold-chain')}>Open Simulator</button>
      </div>
    )
  }

  function ShipmentsStub() {
    const navigate = useNavigate()
    return (
      <div>
        <h1>Shipments Hub</h1>
        <button type="button" onClick={() => navigate('/cold-chain', { state: { shipmentId: 'ship-state-1' } })}>
          Launch From Detail
        </button>
      </div>
    )
  }

  const tree = (
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={initialEntries}>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/dashboard" element={<DashboardStub />} />
              <Route path="/shipments" element={<ShipmentsStub />} />
              <Route path="/cold-chain" element={<ColdChainPage />} />
              {extraRoutes}
            </Route>
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>
  )

  return render(strictMode ? <React.StrictMode>{tree}</React.StrictMode> : tree)
}

function makeShipment(overrides = {}) {
  const id = overrides.id || '65f000000000000000000001'
  return {
    id,
    shipment_id: overrides.shipment_id || 'SHIP-MAH-KAR-001',
    status: 'IN_TRANSIT',
    booking_id: null,
    batch_ids: [],
    allowed_actions: { simulate_telemetry: true },
    ...overrides,
  }
}

describe('ColdChainPage & AppShell comprehensive regression suite', () => {
  beforeEach(() => {
    vi.spyOn(systemApi, 'healthLive').mockResolvedValue({ data: { status: 'ok' } })
    vi.spyOn(freightBookingsApi, 'get').mockResolvedValue({ data: null })
    vi.spyOn(batchesApi, 'get').mockResolvedValue({ data: null })
    vi.spyOn(sensorsApi, 'capabilities').mockResolvedValue({
      data: {
        manual_simulation_available: true,
        automatic_simulation_available: true,
        worker_running: true,
        worker_healthy: true,
        transactions_supported: true,
        driver_profile_linked: true,
      },
    })
    vi.spyOn(sensorsApi, 'readings').mockResolvedValue({ data: [] })
    vi.spyOn(sensorsApi, 'alerts').mockResolvedValue({ data: [] })
    vi.spyOn(sensorsApi, 'sessions').mockResolvedValue({ data: [] })
    vi.spyOn(sensorsApi, 'startSession').mockResolvedValue({ data: null })
    vi.spyOn(sensorsApi, 'nextReading').mockResolvedValue({ data: null })
    vi.spyOn(sensorsApi, 'controlSession').mockResolvedValue({ data: null })
    vi.spyOn(sensorsApi, 'acknowledgeAlert').mockResolvedValue({ data: { message: 'ok' } })
    vi.spyOn(sensorsApi, 'resolveAlert').mockResolvedValue({ data: { message: 'ok' } })
    vi.spyOn(shipmentsApi, 'list').mockResolvedValue({ data: [] })
    vi.spyOn(shipmentsApi, 'get').mockResolvedValue({ data: null })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('1-2. opens simulator cleanly inside AppShell and query param changes do not remount page', async () => {
    const s1 = makeShipment({ id: 'ship-1', shipment_id: 'SHIP-1' })
    const s2 = makeShipment({ id: 'ship-2', shipment_id: 'SHIP-2' })
    shipmentsApi.list.mockImplementation(async ({ status }) => ({
      data: status === 'IN_TRANSIT' ? [s1, s2] : [s1, s2],
    }))

    renderShell()
    expect(await screen.findByText('Cold-Chain Monitoring & Telemetry')).toBeInTheDocument()
    const select = await screen.findByLabelText(/Select Active Shipment/i)
    await waitFor(() => expect(select.value).toBe('ship-1'))

    // Change a local draft dropdown before switching shipment query parameter via URL? No, switching
    // shipment updates ?shipmentId= in URL; verify the same .route-enter DOM element stays mounted.
    const routeEnterBefore = document.querySelector('.route-enter')
    expect(routeEnterBefore).toBeTruthy()
    fireEvent.change(screen.getByLabelText(/Simulation Scenario Profile/i), { target: { value: 'DOOR_OPEN_EVENT' } })

    fireEvent.change(select, { target: { value: 'ship-2' } })
    await waitFor(() => expect(select.value).toBe('ship-2'))
    expect(document.querySelector('.route-enter')).toBe(routeEnterBefore)
    // 6. Shipment changes do not reset unrelated draft scenario configuration when neither has an active session
    expect(screen.getByLabelText(/Simulation Scenario Profile/i)).toHaveValue('DOOR_OPEN_EVENT')
  })

  it('3-4. navigates between pages inside AppShell including rapid navigation', async () => {
    shipmentsApi.list.mockResolvedValue({ data: [makeShipment()] })
    renderShell({ initialEntries: ['/dashboard'] })
    expect(screen.getByRole('heading', { name: 'Dashboard Home' })).toBeInTheDocument()

    // Rapidly click Dashboard -> Shipments -> Cold-Chain
    fireEvent.click(screen.getByRole('link', { name: 'Shipments' }))
    fireEvent.click(screen.getByRole('link', { name: 'Cold-Chain' }))
    expect(await screen.findByText('Cold-Chain Monitoring & Telemetry')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Shipments Hub' })).not.toBeInTheDocument()
  })

  it('5 & 10. deep-link shipment selection retrieves shipments outside page 1 via shipmentsApi.get', async () => {
    const page1Ship = makeShipment({ id: 'ship-p1', shipment_id: 'SHIP-P1' })
    const deepShip = makeShipment({ id: '65f000000000000000000099', shipment_id: 'SHIP-DEEP-99' })
    shipmentsApi.list.mockImplementation(async ({ status }) => ({
      data: status === 'IN_TRANSIT' ? [page1Ship] : [page1Ship],
    }))
    shipmentsApi.get.mockResolvedValue({ data: deepShip })

    renderShell({ initialEntries: ['/cold-chain?shipmentId=SHIP-DEEP-99'] })
    await waitFor(() => expect(shipmentsApi.get).toHaveBeenCalledWith('SHIP-DEEP-99', expect.any(Object)))
    const select = await screen.findByLabelText(/Select Active Shipment/i)
    await waitFor(() => expect(select.value).toBe('65f000000000000000000099'))
    expect(screen.getByText('SHIP-DEEP-99')).toBeInTheDocument()
  })

  it('7. handles empty shipment list with actionable guidance and Shipments link', async () => {
    shipmentsApi.list.mockResolvedValue({ data: [] })
    renderShell()
    expect(await screen.findByText('No in-transit shipments available.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Go to Shipments/i })).toHaveAttribute('href', '/shipments')
    expect(screen.getByRole('button', { name: /Start manual simulation/i })).toBeDisabled()
  })

  it('8 & 28. handles only completed shipments and keeps historical shipments read-only', async () => {
    const delivered = makeShipment({
      id: 'ship-done',
      shipment_id: 'SHIP-DONE',
      status: 'DELIVERED',
      allowed_actions: { simulate_telemetry: false },
    })
    shipmentsApi.list.mockImplementation(async ({ status }) => ({
      data: status === 'IN_TRANSIT' ? [] : [delivered],
    }))
    sensorsApi.readings.mockResolvedValue({
      data: [{
        id: 'r1',
        reading_id: 'SR-1',
        shipment_id: 'ship-done',
        temperature: 10.2,
        humidity: 88.4,
        timestamp: '2026-12-01T10:00:00Z',
        configured_temp_min: 7,
        configured_temp_max: 13,
        configured_humidity_min: 85,
        configured_humidity_max: 95,
        status: 'NORMAL',
      }],
    })

    renderShell()
    expect(await screen.findByText('No in-transit shipments available.')).toBeInTheDocument()
    expect(await screen.findByText('10.2°C')).toBeInTheDocument()
    expect(screen.getByText('Monitoring only')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Start manual simulation/i })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /Simulate reading/i })).not.toBeInTheDocument()
  })

  it('9. prioritizes IN_TRANSIT shipment over newer completed or cancelled shipments', async () => {
    const cancelled = makeShipment({
      id: 'ship-cancel',
      shipment_id: 'SHIP-CANCEL',
      status: 'CANCELLED',
      allowed_actions: { simulate_telemetry: false },
    })
    const inTransit = makeShipment({
      id: 'ship-live',
      shipment_id: 'SHIP-LIVE',
      status: 'IN_TRANSIT',
      allowed_actions: { simulate_telemetry: true },
    })
    shipmentsApi.list.mockImplementation(async ({ status }) => ({
      data: status === 'IN_TRANSIT' ? [inTransit] : [cancelled, inTransit],
    }))

    renderShell()
    const select = await screen.findByLabelText(/Select Active Shipment/i)
    await waitFor(() => expect(select.value).toBe('ship-live'))
    expect(screen.getByRole('button', { name: /Start manual simulation/i })).not.toBeDisabled()
  })

  it('11-12. handles malformed API responses and invalid telemetry without crashing Recharts', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    sensorsApi.readings.mockResolvedValue({
      data: [
        { id: 'r-zero', reading_id: 'SR-Z', temperature: 0, humidity: 0, timestamp: '2026-12-01T10:00:00Z', configured_temp_min: 0, configured_temp_max: 4, status: 'NORMAL' },
        { id: 'r-bad-1', reading_id: 'SR-B1', temperature: null, humidity: 'not-a-number', timestamp: 'bad-date', status: 'NORMAL' },
      ],
    })
    sensorsApi.alerts.mockResolvedValue({ data: { unexpected: true } })
    sensorsApi.sessions.mockResolvedValue({ data: [{ bad: 'session' }] })

    renderShell()
    expect(await screen.findByText('Cold-Chain Monitoring & Telemetry')).toBeInTheDocument()
    expect(await screen.findByText('0.0°C')).toBeInTheDocument()
    expect(screen.getByText('0.0%')).toBeInTheDocument()
    expect(screen.getByText(/non-numeric fields/i)).toBeInTheDocument()

    // Verify telemetry helpers directly
    expect(validNumber(0)).toBe(0)
    expect(validNumber(null)).toBeNull()
    expect(validNumber('')).toBeNull()
    expect(validNumber(true)).toBeNull()
    const norm = normalizeReadings([{ id: '1', temperature: null, humidity: undefined }])
    expect(norm.malformed).toBe(true)
    expect(buildChartData(norm.readings)[0].temperature).toBeNull()
  })

  it('13-15. decouples readings, alerts, and sessions errors so failures do not hide healthy data', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    sensorsApi.readings.mockResolvedValue({
      data: [{
        id: 'r1', reading_id: 'SR-1', temperature: 9.5, humidity: 88.0,
        timestamp: '2026-12-01T10:00:00Z', status: 'NORMAL',
      }],
    })
    sensorsApi.alerts.mockRejectedValue(new Error('Alerts DB timeout'))
    sensorsApi.sessions.mockResolvedValue({
      data: [{
        simulation_id: 'SIM-KEEP',
        shipment_id: s1.id,
        scenario: 'TEMP_EXCURSION',
        state: 'RUNNING',
        sequence: 2,
        simulated_elapsed_seconds: 120,
        playback_speed: 10,
        auto_play: false,
      }],
    })

    renderShell()
    expect(await screen.findByText('9.5°C')).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: 'Pause' })).toBeInTheDocument()
    expect(await screen.findByText(/Failed to refresh sensor alerts/i)).toBeInTheDocument()

    // Now simulate readings failing & session failing independently
    sensorsApi.readings.mockRejectedValue(new Error('Readings failed'))
    sensorsApi.sessions.mockRejectedValue(new Error('Sessions failed'))
    await waitFor(() => expect(screen.getByRole('button', { name: /Refresh readings/i })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: /Refresh readings/i }))
    expect(await screen.findByText(/Failed to refresh sensor readings/i)).toBeInTheDocument()
    expect(await screen.findByText(/Failed to load simulation session state/i)).toBeInTheDocument()
    // Previously loaded telemetry and controls remain preserved during transient refresh errors
    expect(screen.getByText('9.5°C')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pause' })).toBeInTheDocument()
  })

  it('16-18. immediate start response shows controls, prevents duplicate starts, and manual reading updates chart', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    const startGate = deferred()
    let sessionList = []
    let readingsList = []

    sensorsApi.sessions.mockImplementation(async () => ({ data: sessionList }))
    sensorsApi.readings.mockImplementation(async () => ({ data: readingsList }))
    sensorsApi.alerts.mockRejectedValue(new Error('Alerts transiently down'))
    sensorsApi.startSession.mockImplementation(async () => startGate.promise)
    sensorsApi.nextReading.mockImplementation(async () => {
      const r = {
        id: 'r-new', reading_id: 'SR-NEW', shipment_id: s1.id,
        temperature: 11.4, humidity: 89.2, timestamp: '2026-12-01T10:05:00Z',
        configured_temp_min: 7, configured_temp_max: 13,
        configured_humidity_min: 85, configured_humidity_max: 95,
        status: 'NORMAL', simulated_delay: true,
      }
      readingsList = [r]
      if (sessionList[0]) {
        sessionList = [{ ...sessionList[0], sequence: 1, simulated_elapsed_seconds: 60 }]
      }
      return { data: r }
    })

    renderShell()
    const startBtn = await screen.findByRole('button', { name: /Start manual simulation/i })
    await waitFor(() => expect(startBtn).not.toBeDisabled())

    // Double click should only fire ONE startSession mutation
    fireEvent.click(startBtn)
    fireEvent.click(startBtn)
    await waitFor(() => expect(sensorsApi.startSession).toHaveBeenCalledTimes(1))

    const createdSession = {
      simulation_id: 'SIM-IMMEDIATE',
      shipment_id: s1.id,
      scenario: 'NORMAL',
      state: 'RUNNING',
      sequence: 0,
      simulated_elapsed_seconds: 0,
      playback_speed: 1,
      auto_play: false,
    }
    sessionList = [createdSession]
    startGate.resolve({ data: createdSession })

    // Even while alerts fail, start response immediately makes Pause/Stop visible!
    expect(await screen.findByRole('button', { name: 'Pause' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument()
    expect(screen.getByText('Running — Manual')).toBeInTheDocument()

    // Manual reading updates metrics & simulated delay badge immediately
    fireEvent.click(screen.getByRole('button', { name: /Simulate reading/i }))
    expect(await screen.findByText('11.4°C')).toBeInTheDocument()
    expect(screen.getByText('SIMULATED DELAY')).toBeInTheDocument()
  })

  it('19-20. auto-play starts/stops and pause/resume restore authoritative state across navigation', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    let persistedSession = {
      simulation_id: 'SIM-AUTO-1',
      shipment_id: s1.id,
      scenario: 'TEMP_EXCURSION',
      state: 'RUNNING',
      sequence: 3,
      simulated_elapsed_seconds: 180,
      playback_speed: 60,
      auto_play: false,
    }
    sensorsApi.sessions.mockImplementation(async () => ({ data: [persistedSession] }))
    sensorsApi.controlSession.mockImplementation(async (_, __, action) => {
      if (action === 'auto-start') persistedSession = { ...persistedSession, auto_play: true }
      if (action === 'auto-stop') persistedSession = { ...persistedSession, auto_play: false }
      if (action === 'pause') persistedSession = { ...persistedSession, state: 'PAUSED' }
      if (action === 'resume') persistedSession = { ...persistedSession, state: 'RUNNING' }
      if (action === 'stop') persistedSession = { ...persistedSession, state: 'STOPPED', auto_play: false }
      return { data: persistedSession }
    })

    renderShell()
    // Persisted session scenario & playback speed restored into dropdowns
    await waitFor(() => expect(screen.getByLabelText(/Simulation Scenario Profile/i)).toHaveValue('TEMP_EXCURSION'))
    expect(screen.getByLabelText(/Playback speed/i)).toHaveValue('60')
    expect(screen.getByText('Running — Manual')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Start auto-play' }))
    expect(await screen.findByRole('button', { name: 'Stop auto-play' })).toBeInTheDocument()
    expect(screen.getByText('Running — Automatic')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Stop auto-play' }))
    expect(await screen.findByRole('button', { name: 'Start auto-play' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
    expect(await screen.findByRole('button', { name: 'Resume' })).toBeInTheDocument()
    expect(screen.getByText('Paused')).toBeInTheDocument()

    // Navigate away and return -> paused state & scenario/speed are preserved
    fireEvent.click(screen.getByRole('link', { name: 'Shipments' }))
    expect(await screen.findByRole('heading', { name: 'Shipments Hub' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: 'Cold-Chain' }))
    expect(await screen.findByRole('button', { name: 'Resume' })).toBeInTheDocument()
    expect(screen.getByLabelText(/Simulation Scenario Profile/i)).toHaveValue('TEMP_EXCURSION')

    fireEvent.click(screen.getByRole('button', { name: 'Resume' }))
    expect(await screen.findByRole('button', { name: 'Pause' })).toBeInTheDocument()
  })

  it('21. switching shipments never displays stale telemetry from previous shipment', async () => {
    const s1 = makeShipment({ id: 'ship-A', shipment_id: 'SHIP-A' })
    const s2 = makeShipment({ id: 'ship-B', shipment_id: 'SHIP-B' })
    const shipBReadingsGate = deferred()
    shipmentsApi.list.mockResolvedValue({ data: [s1, s2] })
    sensorsApi.readings.mockImplementation(async (sid) => {
      if (sid === 'ship-A') {
        return { data: [{ id: 'ra', reading_id: 'SR-A', shipment_id: 'ship-A', temperature: 8.1, humidity: 86.0, timestamp: '2026-12-01T10:00:00Z', status: 'NORMAL' }] }
      }
      return shipBReadingsGate.promise
    })

    renderShell()
    expect(await screen.findByText('8.1°C')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Select Active Shipment/i), { target: { value: 'ship-B' } })
    await waitFor(() => expect(screen.queryByText('8.1°C')).not.toBeInTheDocument())
    expect(screen.getByText(/Loading sensor telemetry/i)).toBeInTheDocument()

    shipBReadingsGate.resolve({
      data: [{ id: 'rb', reading_id: 'SR-B', shipment_id: 'ship-B', temperature: 15.7, humidity: 93.0, timestamp: '2026-12-01T10:01:00Z', status: 'CRITICAL' }],
    })
    expect(await screen.findByText('15.7°C')).toBeInTheDocument()
    expect(screen.queryByText('8.1°C')).not.toBeInTheDocument()
  })

  it('22-23. polling stops on unmount and slow responses do not cause overlapping requests', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    sensorsApi.sessions.mockResolvedValue({
      data: [{
        simulation_id: 'SIM-POLL',
        shipment_id: s1.id,
        scenario: 'NORMAL',
        state: 'RUNNING',
        sequence: 1,
        simulated_elapsed_seconds: 60,
        playback_speed: 60,
        auto_play: true,
      }],
    })

    let inFlightReadings = 0
    let maxConcurrentReadings = 0
    let pendingGate = null
    sensorsApi.readings.mockImplementation(async () => {
      inFlightReadings += 1
      maxConcurrentReadings = Math.max(maxConcurrentReadings, inFlightReadings)
      const g = deferred()
      pendingGate = g
      try {
        return await g.promise
      } finally {
        inFlightReadings -= 1
      }
    })

    renderShell()
    await waitFor(() => expect(sensorsApi.readings).toHaveBeenCalledTimes(1))
    // Resolve first call and verify polling runs cleanly later without overlap
    pendingGate.resolve({ data: [] })
    await waitFor(() => expect(inFlightReadings).toBe(0))
    expect(maxConcurrentReadings).toBe(1)

    // Leave the page -> polling stops and zero extra reading fetches occur
    const callsBeforeLeave = sensorsApi.readings.mock.calls.length
    fireEvent.click(screen.getByRole('link', { name: 'Shipments' }))
    expect(await screen.findByRole('heading', { name: 'Shipments Hub' })).toBeInTheDocument()
    await new Promise(r => setTimeout(r, 100))
    expect(sensorsApi.readings.mock.calls.length).toBe(callsBeforeLeave)
  })

  it('24-26. displays WARNING to CRITICAL alert escalation and performs distinct acknowledge and resolve', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    let alertDoc = {
      id: 'al-1',
      alert_id: 'ALERT-1',
      shipment_id: s1.id,
      alert_type: 'TEMPERATURE',
      severity: 'WARNING',
      observed_value: 14.0,
      configured_min: 7,
      configured_max: 13,
      status: 'ACTIVE',
      created_at: '2026-12-01T10:00:00Z',
    }
    sensorsApi.alerts.mockImplementation(async () => ({ data: [alertDoc] }))
    sensorsApi.acknowledgeAlert.mockImplementation(async () => {
      alertDoc = { ...alertDoc, acknowledged_by: 'usr-1', acknowledged_at: '2026-12-01T10:01:00Z' }
      return { data: { message: 'Alert acknowledged' } }
    })
    sensorsApi.resolveAlert.mockImplementation(async (_, { corrective_action }) => {
      alertDoc = {
        ...alertDoc,
        status: 'RESOLVED',
        resolved_by: 'usr-1',
        resolved_at: '2026-12-01T10:02:00Z',
        corrective_action,
      }
      return { data: { message: 'Alert resolved' } }
    })

    renderShell()
    expect(await screen.findByText('WARNING')).toBeInTheDocument()

    // Escalate alert severity on backend without changing id/status/acknowledged_at
    alertDoc = { ...alertDoc, severity: 'CRITICAL', observed_value: 14.8 }
    await waitFor(() => expect(screen.getByRole('button', { name: /Refresh readings/i })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: /Refresh readings/i }))
    expect(await screen.findByText('CRITICAL')).toBeInTheDocument()
    expect(screen.queryByText('WARNING')).not.toBeInTheDocument()

    // Acknowledge does not resolve
    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge' }))
    await waitFor(() => expect(sensorsApi.acknowledgeAlert).toHaveBeenCalledWith('al-1'))
    expect(await screen.findByText(/Ack: by usr-1/i)).toBeInTheDocument()
    expect(screen.getByText('ACTIVE')).toBeInTheDocument()

    // Resolve persists corrective action
    fireEvent.click(screen.getByRole('button', { name: 'Resolve' }))
    fireEvent.change(screen.getByLabelText(/Corrective Action Taken/i), {
      target: { value: 'Set reefer back to 10C' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Action' }))
    await waitFor(() =>
      expect(sensorsApi.resolveAlert).toHaveBeenCalledWith('al-1', { corrective_action: 'Set reefer back to 10C' })
    )
    expect(await screen.findByText(/Resolved: Set reefer back to 10C/i)).toBeInTheDocument()
  })

  it('27. displays Worker unavailable state and disables automatic controls', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    sensorsApi.capabilities.mockResolvedValue({
      data: {
        manual_simulation_available: true,
        automatic_simulation_available: false,
        worker_running: false,
        worker_healthy: false,
        transactions_supported: false,
      },
    })

    renderShell()
    expect(await screen.findByText('Worker unavailable')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Start automatic simulation/i })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Start manual simulation/i })).not.toBeDisabled()
  })

  it('29. unauthorized roles (Buyer) only see read-only monitoring without simulation controls', async () => {
    const s1 = makeShipment({ allowed_actions: { simulate_telemetry: false } })
    shipmentsApi.list.mockResolvedValue({ data: [s1] })

    renderShell({ auth: makeAuth({ role: 'BUYER', permissions: BUYER_PERMS }) })
    expect(await screen.findByText(/Read-only monitoring view/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Start manual simulation/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Simulate reading/i })).not.toBeInTheDocument()
  })

  it('30. PageErrorBoundary catches routed page errors while keeping Sidebar and navigation working', async () => {
    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    let shouldCrash = true
    function CrashPage() {
      if (shouldCrash) throw new Error('Simulated chart crash')
      return <h1>Recovered Page</h1>
    }

    renderShell({
      initialEntries: ['/crash-test'],
      extraRoutes: <Route path="/crash-test" element={<CrashPage />} />,
    })

    expect(await screen.findByRole('alert')).toHaveTextContent(/Something went wrong while rendering this page/i)
    // Sidebar navigation stays alive!
    expect(screen.getByRole('link', { name: 'Cold-Chain' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Dashboard' })).toBeInTheDocument()

    // Retry recovers when error clears
    shouldCrash = false
    fireEvent.click(screen.getByRole('button', { name: /Retry/i }))
    expect(await screen.findByRole('heading', { name: 'Recovered Page' })).toBeInTheDocument()

    consoleSpy.mockRestore()
  })

  it('31. React StrictMode does not cause runaway shipment or telemetry requests', async () => {
    const s1 = makeShipment()
    shipmentsApi.list.mockResolvedValue({ data: [s1] })
    renderShell({ strictMode: true })

    expect(await screen.findByText('Cold-Chain Monitoring & Telemetry')).toBeInTheDocument()
    await waitFor(() => expect(sensorsApi.readings).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 80))

    // Bounded query deduplication ensures no runaway fetch loop under StrictMode
    expect(shipmentsApi.list.mock.calls.length).toBeLessThanOrEqual(4)
    expect(sensorsApi.readings.mock.calls.length).toBeLessThanOrEqual(2)
  })
})

describe('pagination.js defensive safeguards', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('issues single bounded request when page is specified and rejects repeated/malformed pages', async () => {
    const getSpy = vi.spyOn(apiClient, 'get')
    getSpy.mockResolvedValueOnce({ data: [{ id: '1' }] })
    await listRecords('/shipments', { page: 1, page_size: 50, status: 'IN_TRANSIT' })
    expect(getSpy).toHaveBeenCalledTimes(1)
    expect(getSpy).toHaveBeenCalledWith('/shipments', expect.objectContaining({
      params: { page: 1, page_size: 50, status: 'IN_TRANSIT' },
    }))

    // Missing total with full array pages terminates cleanly on shorter final page
    getSpy.mockResolvedValueOnce({ data: [{ id: 'a' }, { id: 'b' }] })
    getSpy.mockResolvedValueOnce({ data: [{ id: 'c' }] })
    const res = await listRecords('/shipments', { page_size: 2 })
    expect(res.data).toHaveLength(3)

    // Repeated page detection stops infinite loops
    getSpy.mockResolvedValueOnce({ data: [{ id: 'dup-1' }, { id: 'dup-2' }] })
    getSpy.mockResolvedValueOnce({ data: [{ id: 'dup-1' }, { id: 'dup-2' }] })
    await expect(listRecords('/shipments', { page_size: 2 })).rejects.toThrow(/Repeated pagination page/i)

    // Malformed payload shape throws explicitly
    getSpy.mockResolvedValueOnce({ data: { invalid: true } })
    await expect(listRecords('/shipments', { page_size: 2 })).rejects.toThrow(/Unexpected list response format/i)
  })
})
