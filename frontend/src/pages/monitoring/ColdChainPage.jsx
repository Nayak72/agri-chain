import React, { useState, useEffect, useMemo, useRef } from 'react'
import { useSearchParams, useLocation, Link } from 'react-router-dom'
import { tokenStore } from '../../api/client'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Thermometer,
  Droplets,
  Activity,
  FastForward,
  AlertTriangle,
  CheckCircle2,
  ShieldAlert,
  Radio,
  Clock,
  MapPin,
  RefreshCw,
  Package,
  Play,
  Pause,
  Square,
} from 'lucide-react'
import {
  ResponsiveContainer,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ReferenceLine,
} from 'recharts'
import { Dialog, DialogContent } from '@/components/ui/dialog'
import { sensorsApi } from '../../api/monitoring.api'
import { shipmentsApi, freightBookingsApi } from '../../api/commerce.api'
import { batchesApi } from '../../api/agriculture.api'
import { formatDate, getApiError } from '../../utils'
import { ROLES, normalizeRole } from '../../constants/roles'
import {
  validNumber,
  formatMetricNumber,
  formatThresholdRange,
  formatTelemetryTime,
  extractArrayPayload,
  normalizeReadings,
  buildChartData,
  normalizeAlerts,
  normalizeSessions,
} from '../../utils/telemetry'
import PageHeader from '../../components/common/PageHeader'
import StatusBadge from '../../components/common/StatusBadge'
import ChartErrorBoundary from '../../components/common/ChartErrorBoundary'
import { useAuth } from '../../context/AuthContext'

const SCENARIOS = [
  { value: 'NORMAL', label: 'Normal' },
  { value: 'TRANSIT_DELAY', label: 'Transit delay (extended journey, normal specs)' },
  { value: 'TEMP_EXCURSION', label: 'Temperature excursion' },
  { value: 'HUMIDITY_EXCURSION', label: 'Humidity excursion' },
  { value: 'DOOR_OPEN_EVENT', label: 'Door-open disturbance' },
  { value: 'REFRIGERATION_FAILURE', label: 'Refrigeration failure' },
  { value: 'RECOVERY_AFTER_EXCURSION', label: 'Recovery after excursion' },
]

const PLAYBACK_SPEEDS = [1, 5, 10, 60]
const BOOKING_VIEW_ROLES = [ROLES.ADMIN, ROLES.TRANSPORTER, ROLES.BUYER, ROLES.FARMER]
const BATCH_VIEW_ROLES = [ROLES.ADMIN, ROLES.FARMER, ROLES.WAREHOUSE_MANAGER, ROLES.BUYER]

function getShipmentCanonicalId(shipment) {
  if (!shipment || typeof shipment !== 'object') return ''
  return shipment.id || shipment._id || shipment.shipment_id || ''
}

function getShipmentPublicLabel(shipment) {
  const id = getShipmentCanonicalId(shipment)
  return (
    shipment?.shipment_id ||
    shipment?.tracking_number ||
    shipment?.shipment_number ||
    (id ? id.slice(-8) : 'Unknown')
  )
}

function matchesShipmentIdentifier(shipment, target) {
  if (!shipment || !target) return false
  return (
    shipment.id === target ||
    shipment._id === target ||
    shipment.shipment_id === target
  )
}

function isQueryRetryable(failureCount, error) {
  const status = error?.response?.status
  if (status && status >= 400 && status < 500) {
    return false
  }
  return failureCount < 2
}

function isSimulateEligible(shipment, hasSimulatePermission) {
  if (!hasSimulatePermission || !shipment) return false
  if (shipment.allowed_actions && typeof shipment.allowed_actions.simulate_telemetry === 'boolean') {
    return shipment.allowed_actions.simulate_telemetry && shipment.status === 'IN_TRANSIT'
  }
  return shipment.status === 'IN_TRANSIT'
}

export default function ColdChainPage() {
  const queryClient = useQueryClient()
  const { user, can } = useAuth()
  const userRole = normalizeRole(user?.role)
  const [searchParams, setSearchParams] = useSearchParams()
  const location = useLocation()

  const urlShipmentId = searchParams.get('shipmentId') || ''
  const stateShipmentId = location.state?.shipmentId || ''
  const requestedId = urlShipmentId || stateShipmentId

  const [historyPage, setHistoryPage] = useState(1)
  const [draftScenario, setDraftScenario] = useState('NORMAL')
  const [draftPlaybackSpeed, setDraftPlaybackSpeed] = useState(1)
  const [actionError, setActionError] = useState(null)
  const [successMsg, setSuccessMsg] = useState(null)
  const [activeAlertModal, setActiveAlertModal] = useState(null)
  const [correctiveAction, setCorrectiveAction] = useState('')

  const [historySession, setHistorySession] = useState('current')
  const [alertStatus, setAlertStatus] = useState('ACTIVE')
  const [alertPage, setAlertPage] = useState(1)
  const [readingPage, setReadingPage] = useState(1)
  const viewRef = useRef(null)
  const retryReading = useRef(null)
  const msgTimerRef = useRef(null)
  const lastTelemetryDurationRef = useRef(1500)
  const prevActiveSessionIdRef = useRef(null)
  const inFlightMutationRef = useRef(false)

  const triggerMutation = (mutation, variables) => {
    if (inFlightMutationRef.current?.view === viewRef.current) return
    const operation = { id: crypto.randomUUID(), view: viewRef.current }
    inFlightMutationRef.current = operation
    mutation.mutate({ ...variables, view: operation.view, operationId: operation.id, generation: tokenStore.generation() })
  }

  useEffect(() => {
    return () => {
      viewRef.current = null
      if (msgTimerRef.current) clearTimeout(msgTimerRef.current)
    }
  }, [])

  const showSuccessBanner = (message, duration = 2500) => {
    setSuccessMsg(message)
    if (msgTimerRef.current) clearTimeout(msgTimerRef.current)
    msgTimerRef.current = setTimeout(() => setSuccessMsg(null), duration)
  }

  // 1. Active in-transit shipments (bounded page 1, page_size 50)
  const activeShipmentsQuery = useQuery({
    queryKey: ['cold-chain', 'active-shipments', user?.id, 1],
    queryFn: async ({ signal }) => {
      const res = await shipmentsApi.list({ page: 1, page_size: 50, status: 'IN_TRANSIT' }, { signal })
      return extractArrayPayload(res.data).items
    },
    staleTime: 20_000,
    retry: isQueryRetryable,
  })

  // 2. Bounded historical shipments (explicit pagination)
  const historicalShipmentsQuery = useQuery({
    queryKey: ['cold-chain', 'historical-shipments', user?.id, historyPage],
    queryFn: async ({ signal }) => {
      const res = await shipmentsApi.list({ page: historyPage, page_size: 20 }, { signal })
      return extractArrayPayload(res.data).items
    },
    staleTime: 30_000,
    retry: isQueryRetryable,
  })

  const activeShipments = useMemo(() => {
    const items = Array.isArray(activeShipmentsQuery.data) ? activeShipmentsQuery.data : []
    return items.filter(s => s && typeof s === 'object' && s.status === 'IN_TRANSIT')
  }, [activeShipmentsQuery.data])

  const rawHistoricalList = useMemo(() => {
    return Array.isArray(historicalShipmentsQuery.data) ? historicalShipmentsQuery.data : []
  }, [historicalShipmentsQuery.data])

  const historicalShipments = useMemo(() => {
    const activeIds = new Set(activeShipments.map(getShipmentCanonicalId))
    return rawHistoricalList.filter(
      s => s && typeof s === 'object' && s.status !== 'IN_TRANSIT' && !activeIds.has(getShipmentCanonicalId(s))
    )
  }, [rawHistoricalList, activeShipments])

  const matchedFromLists = useMemo(() => {
    if (!requestedId) return null
    return (
      activeShipments.find(s => matchesShipmentIdentifier(s, requestedId)) ||
      historicalShipments.find(s => matchesShipmentIdentifier(s, requestedId)) ||
      rawHistoricalList.find(s => matchesShipmentIdentifier(s, requestedId)) ||
      null
    )
  }, [requestedId, activeShipments, historicalShipments, rawHistoricalList])

  const listResolutionSettled =
    (!activeShipmentsQuery.isPending || activeShipmentsQuery.isError) &&
    (!historicalShipmentsQuery.isPending || historicalShipmentsQuery.isError)

  // 3. Individual shipment fallback for deep links outside page 1
  const requestedShipmentQuery = useQuery({
    queryKey: ['cold-chain', 'shipment', requestedId, user?.id],
    queryFn: async ({ signal }) => {
      const res = await shipmentsApi.get(requestedId, { signal })
      return res.data
    },
    enabled: Boolean(requestedId && listResolutionSettled),
    initialData: matchedFromLists || undefined,
    refetchInterval: query => ['DELIVERED', 'PARTIALLY_DELIVERED', 'DELIVERY_REJECTED', 'CANCELLED'].includes(query.state.data?.status) ? false : 12_000,
    staleTime: 20_000,
    retry: isQueryRetryable,
  })

  const selectedShipment = useMemo(() => {
    if (requestedId) {
      if (requestedShipmentQuery.data) return requestedShipmentQuery.data
      if (matchedFromLists) return matchedFromLists
      return null
    }
    return activeShipments[0] || historicalShipments[0] || null
  }, [requestedId, matchedFromLists, requestedShipmentQuery.data, activeShipments, historicalShipments])

  const selectedShipmentId = getShipmentCanonicalId(selectedShipment)

  // Synchronize URL query parameter only when resolved canonical shipment ID differs.
  useEffect(() => {
    if (!selectedShipmentId) return
    if (searchParams.get('shipmentId') === selectedShipmentId) return
    setSearchParams(
      prev => {
        const next = new URLSearchParams(prev)
        next.set('shipmentId', selectedShipmentId)
        return next
      },
      { replace: true }
    )
  }, [selectedShipmentId, searchParams, setSearchParams])

  const handleSelectShipment = (nextId) => {
    setActiveAlertModal(null)
    setCorrectiveAction('')
    setActionError(null)
    setSuccessMsg(null)
    setSearchParams(
      prev => {
        const next = new URLSearchParams(prev)
        if (nextId) {
          next.set('shipmentId', nextId)
        } else {
          next.delete('shipmentId')
        }
        return next
      },
      { replace: false }
    )
  }

  // Combine selector options into Active vs Historical groups, including deep-linked item if outside page 1
  const { activeOptions, historicalOptions } = useMemo(() => {
    const activeMap = new Map()
    const histMap = new Map()

    for (const s of activeShipments) {
      const id = getShipmentCanonicalId(s)
      if (id) activeMap.set(id, s)
    }
    for (const s of historicalShipments) {
      const id = getShipmentCanonicalId(s)
      if (id && !activeMap.has(id)) histMap.set(id, s)
    }

    if (selectedShipment && selectedShipmentId) {
      if (selectedShipment.status === 'IN_TRANSIT') {
        if (!activeMap.has(selectedShipmentId)) activeMap.set(selectedShipmentId, selectedShipment)
      } else if (!histMap.has(selectedShipmentId) && !activeMap.has(selectedShipmentId)) {
        histMap.set(selectedShipmentId, selectedShipment)
      }
    }

    return {
      activeOptions: Array.from(activeMap.values()),
      historicalOptions: Array.from(histMap.values()),
    }
  }, [activeShipments, historicalShipments, selectedShipment, selectedShipmentId])

  // 4. Simulator backend capabilities & worker health
  const capabilitiesQuery = useQuery({
    queryKey: ['cold-chain', 'capabilities', user?.id],
    queryFn: async ({ signal }) => {
      const res = await sensorsApi.capabilities({ signal })
      return res.data
    },
    staleTime: 15_000,
    retry: isQueryRetryable,
    refetchInterval: 30_000,
  })

  const capabilities = capabilitiesQuery.data || null

  // 5. Simulation sessions for selected shipment
  const sessionsQuery = useQuery({
    queryKey: ['cold-chain', 'sessions', selectedShipmentId],
    queryFn: async ({ signal }) => {
      const res = await sensorsApi.sessions(selectedShipmentId, { signal })
      return res.data
    },
    enabled: Boolean(selectedShipmentId),
    staleTime: 5_000,
    retry: isQueryRetryable,
    refetchInterval: (query) => {
      const parsed = normalizeSessions(query.state.data || [])
      const current = parsed.sessions.find(s => s.state === 'RUNNING' || s.state === 'PAUSED')
      if (
        !current ||
        current.state !== 'RUNNING' ||
        !current.auto_play ||
        selectedShipment?.status !== 'IN_TRANSIT' ||
        (capabilities && !capabilities.automatic_simulation_available)
      ) {
        return selectedShipment?.status === 'IN_TRANSIT' || current ? 7_500 : false
      }
      return Math.min(5_000, Math.max(2_500, Math.round(lastTelemetryDurationRef.current * 2)))
    },
  })

  const parsedSessions = useMemo(
    () => (sessionsQuery.data !== undefined ? normalizeSessions(sessionsQuery.data) : { sessions: [], malformed: false }),
    [sessionsQuery.data]
  )

  const activeSession = useMemo(
    () => parsedSessions.sessions.find(s => s.state === 'RUNNING' || s.state === 'PAUSED') || null,
    [parsedSessions.sessions]
  )

  const latestStoppedSession = useMemo(
    () => (!activeSession ? parsedSessions.sessions.find(s => s.state === 'STOPPED') || null : null),
    [activeSession, parsedSessions.sessions]
  )

  useEffect(() => {
    const prevId = prevActiveSessionIdRef.current
    const currentId = activeSession?.simulation_id || null
    if (prevId && !currentId && latestStoppedSession?.simulation_id === prevId && latestStoppedSession?.stop_reason === 'SHIPMENT_NO_LONGER_IN_TRANSIT') {
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'active-shipments'] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'historical-shipments'] })
      if (selectedShipmentId) {
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'shipment', selectedShipmentId] })
      }
    }
    prevActiveSessionIdRef.current = currentId
  }, [activeSession?.simulation_id, latestStoppedSession?.simulation_id, latestStoppedSession?.stop_reason, queryClient, selectedShipmentId])

  const isAutoPlaying = Boolean(
    activeSession &&
    activeSession.state === 'RUNNING' &&
    activeSession.auto_play &&
    selectedShipment?.status === 'IN_TRANSIT'
  )

  const adaptivePollingMs = useMemo(() => {
    if (!isAutoPlaying) return false
    if (capabilities && !capabilities.automatic_simulation_available) return false
    return Math.min(10_000, Math.max(2_500, Math.round(lastTelemetryDurationRef.current * 2)))
  }, [isAutoPlaying, capabilities])

  // 6. Sensor readings (independent query)
  const view = JSON.stringify([user?.id, selectedShipmentId])
  viewRef.current = view
  const filterSession = historySession === 'current' ? activeSession?.simulation_id : historySession === 'all' ? null : historySession
  useEffect(() => {
    setHistorySession('current')
    setReadingPage(1)
    setAlertPage(1)
    setActionError(null)
    setSuccessMsg(null)
    setActiveAlertModal(null)
    setCorrectiveAction('')
  }, [view])
  const readingsQuery = useQuery({
    queryKey: ['cold-chain', 'readings', selectedShipmentId, filterSession || 'all', readingPage],
    queryFn: async ({ signal }) => {
      const start = typeof performance !== 'undefined' ? performance.now() : Date.now()
      const res = await sensorsApi.readings(selectedShipmentId, { page_size: 60, page: readingPage, ...(filterSession ? { simulation_id: filterSession } : {}) }, { signal })
      const elapsed = (typeof performance !== 'undefined' ? performance.now() : Date.now()) - start
      if (Number.isFinite(elapsed) && elapsed >= 0) {
        lastTelemetryDurationRef.current = elapsed
      }
      return res.data
    },
    enabled: Boolean(selectedShipmentId) && !sessionsQuery.isPending,
    staleTime: 5_000,
    retry: isQueryRetryable,
    refetchInterval: adaptivePollingMs,
  })

  // 7. Sensor alerts (independent query, structural sharing preserves severity escalation)
  const alertsQuery = useQuery({
    queryKey: ['cold-chain', 'alerts', selectedShipmentId, alertStatus, alertPage],
    queryFn: async ({ signal }) => {
      const res = await sensorsApi.alerts(selectedShipmentId, { page_size: 20, status: alertStatus, page: alertPage }, { signal })
      return { items: res.data, activeCount: Number(res.headers?.["x-active-count"] ?? NaN) }
    },
    enabled: Boolean(selectedShipmentId),
    staleTime: 5_000,
    retry: isQueryRetryable,
    refetchInterval: adaptivePollingMs,
  })

  // Optional authorized booking & batch queries for Section A metadata (never requested for unauthorized roles)
  const bookingQuery = useQuery({
    queryKey: ['cold-chain', 'booking', selectedShipment?.booking_id],
    queryFn: ({ signal }) => freightBookingsApi.get(selectedShipment.booking_id, { signal }).then(r => r.data),
    enabled: Boolean(selectedShipment?.booking_id && BOOKING_VIEW_ROLES.includes(userRole)),
    staleTime: 60_000,
    retry: false,
  })

  const firstBatchId = selectedShipment?.batch_ids?.[0] || ''
  const batchQuery = useQuery({
    queryKey: ['cold-chain', 'batch', firstBatchId],
    queryFn: ({ signal }) => batchesApi.get(firstBatchId, { signal }).then(r => r.data),
    enabled: Boolean(firstBatchId && BATCH_VIEW_ROLES.includes(userRole)),
    staleTime: 60_000,
    retry: false,
  })

  const parsedReadings = useMemo(
    () => (readingsQuery.data !== undefined ? normalizeReadings(readingsQuery.data) : { readings: [], malformed: false }),
    [readingsQuery.data]
  )
  const readings = parsedReadings.readings

  const parsedAlerts = useMemo(
    () => (alertsQuery.data !== undefined ? normalizeAlerts(alertsQuery.data.items) : { alerts: [], malformed: false }),
    [alertsQuery.data]
  )
  const alerts = parsedAlerts.alerts

  const latestReading = readings.length > 0 ? readings[readings.length - 1] : null
  const chartData = useMemo(() => buildChartData(readings), [readings])

  const tempMin = validNumber(latestReading?.configured_temp_min)
  const tempMax = validNumber(latestReading?.configured_temp_max)
  const humMin = validNumber(latestReading?.configured_humidity_min)
  const humMax = validNumber(latestReading?.configured_humidity_max)

  // Authoritative session restoration: active session overrides draft selectors
  const displayedScenario = activeSession?.scenario || draftScenario
  const displayedPlaybackSpeed = validNumber(activeSession?.playback_speed) ?? draftPlaybackSpeed

  const speedOptions = useMemo(() => {
    const base = [...PLAYBACK_SPEEDS]
    if (!base.includes(displayedPlaybackSpeed)) {
      base.push(displayedPlaybackSpeed)
      base.sort((a, b) => a - b)
    }
    return base
  }, [displayedPlaybackSpeed])

  const isCurrentOperation = variables =>
    variables.generation === tokenStore.generation() && variables.view === viewRef.current &&
    inFlightMutationRef.current?.id === variables.operationId

  const applyCompletion = (variables, shipmentId) => {
    if (isCurrentOperation(variables)) return true
    if (variables.generation === tokenStore.generation() && viewRef.current) {
      for (const resource of ['sessions', 'readings', 'alerts']) {
        queryClient.invalidateQueries({ queryKey: ['cold-chain', resource, shipmentId] })
      }
    }
    return false
  }

  const finishOperation = (_, error, variables) => {
    if (inFlightMutationRef.current?.id === variables.operationId) inFlightMutationRef.current = null
  }

  // Mutations (non-idempotent actions: retry: false)
  const startSessionMutation = useMutation({
    retry: false,
    mutationFn: async ({ shipmentId, scenario, playbackSpeed, autoPlay }) => {
      const res = await sensorsApi.startSession(shipmentId, {
        scenario,
        playback_speed: playbackSpeed,
        auto_play: autoPlay,
      })
      return { session: res.data, shipmentId, autoPlay }
    },
    onSuccess: ({ session, shipmentId, autoPlay }, variables) => {
      if (!applyCompletion(variables, shipmentId)) return
      setActionError(null)
      queryClient.setQueryData(['cold-chain', 'sessions', shipmentId], prev => {
        const list = Array.isArray(prev) ? prev.filter(s => s.simulation_id !== session.simulation_id) : []
        return [session, ...list]
      })
      showSuccessBanner(
        autoPlay ? 'Automatic simulation session started' : 'Manual simulation session started'
      )
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'readings', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'alerts', shipmentId] })
    },
    onError: (err, variables) => {
      if (!isCurrentOperation(variables)) return
      const parsed = getApiError(err, 'Failed to start simulation')
      setActionError(parsed.message)
      if (err?.response?.status === 409 && variables?.shipmentId) {
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', variables.shipmentId] })
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'active-shipments'] })
      }
    },
    onSettled: finishOperation,
  })

  const controlSessionMutation = useMutation({
    retry: false,
    mutationFn: async ({ shipmentId, simulationId, action }) => {
      const res = await sensorsApi.controlSession(shipmentId, simulationId, action)
      return { session: res.data, shipmentId, action }
    },
    onSuccess: ({ session, shipmentId, action }, variables) => {
      if (!applyCompletion(variables, shipmentId)) return
      setActionError(null)
      if (session && session.simulation_id) {
        queryClient.setQueryData(['cold-chain', 'sessions', shipmentId], prev => {
          const list = Array.isArray(prev) ? prev : []
          const exists = list.some(item => item.simulation_id === session.simulation_id)
          if (exists) {
            return list.map(item => (item.simulation_id === session.simulation_id ? session : item))
          }
          return [session, ...list]
        })
      }
      const actionLabels = {
        pause: 'Simulation paused',
        resume: 'Simulation resumed',
        stop: 'Simulation stopped',
        'auto-start': 'Automatic playback enabled',
        'auto-stop': 'Automatic playback stopped',
      }
      showSuccessBanner(actionLabels[action] || 'Simulation updated')
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'readings', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'alerts', shipmentId] })
    },
    onError: (err, variables) => {
      if (!isCurrentOperation(variables)) return
      const parsed = getApiError(err, 'Simulation control failed')
      setActionError(parsed.message)
      if (err?.response?.status === 409 && variables?.shipmentId) {
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', variables.shipmentId] })
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'active-shipments'] })
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'shipment', variables.shipmentId] })
      }
    },
    onSettled: finishOperation,
  })

  const nextReadingMutation = useMutation({
    retry: false,
    mutationFn: async ({ shipmentId, scenario, sessionId }) => {
      const key = JSON.stringify([view, shipmentId, sessionId])
      if (retryReading.current?.key !== key) retryReading.current = { key, id: crypto.randomUUID() }
      const res = await sensorsApi.nextReading(shipmentId, scenario, sessionId, {}, retryReading.current.id)
      if (retryReading.current?.key === key) retryReading.current = null
      return { reading: res.data, shipmentId, sessionId }
    },
    onSuccess: ({ reading, shipmentId, sessionId }, variables) => {
      if (!applyCompletion(variables, shipmentId)) return
      setActionError(null)
      if (reading && typeof reading === 'object') {
        queryClient.setQueryData(['cold-chain', 'readings', shipmentId, sessionId || 'all', 1], prev => {
          const list = Array.isArray(prev) ? prev : []
          if (reading.reading_id && list.some(r => r.reading_id === reading.reading_id)) {
            return list
          }
          return [reading, ...list].slice(0, 60)
        })
      }
      if (sessionId) {
        queryClient.setQueryData(['cold-chain', 'sessions', shipmentId], prev => {
          if (!Array.isArray(prev)) return prev
          return prev.map(item =>
            item.simulation_id === sessionId
              ? {
                  ...item,
                  sequence: (validNumber(item.sequence) ?? 0) + 1,
                  simulated_elapsed_seconds:
                    (validNumber(item.simulated_elapsed_seconds) ?? 0) +
                    (validNumber(item.interval_seconds) ?? 60),
                }
              : item
          )
        })
      }
      showSuccessBanner('Manual reading generated')
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'readings', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'alerts', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', shipmentId] })
    },
    onError: (err, variables) => {
      if (!isCurrentOperation(variables)) return
      const parsed = getApiError(err, 'Failed to trigger single reading')
      setActionError(parsed.message)
      if (err?.response?.status === 409 && variables?.shipmentId) {
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', variables.shipmentId] })
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'active-shipments'] })
      }
    },
    onSettled: finishOperation,
  })

  const acknowledgeAlertMutation = useMutation({
    retry: false,
    mutationFn: async ({ alertId, shipmentId }) => {
      const res = await sensorsApi.acknowledgeAlert(alertId)
      return { data: res.data, shipmentId }
    },
    onSuccess: ({ shipmentId }, variables) => {
      if (!applyCompletion(variables, shipmentId)) return
      setActionError(null)
      showSuccessBanner('Alert acknowledged')
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'alerts', shipmentId] })
    },
    onError: (err, variables) => {
      if (!isCurrentOperation(variables)) return
      setActionError(getApiError(err, 'Failed to acknowledge alert').message)
    },
    onSettled: finishOperation,
  })

  const resolveAlertMutation = useMutation({
    retry: false,
    mutationFn: async ({ alertId, actionText, shipmentId }) => {
      const res = await sensorsApi.resolveAlert(alertId, { corrective_action: actionText })
      return { data: res.data, shipmentId }
    },
    onSuccess: ({ shipmentId }, variables) => {
      if (!applyCompletion(variables, shipmentId)) return
      setActionError(null)
      setActiveAlertModal(null)
      setCorrectiveAction('')
      showSuccessBanner('Alert resolved and ledger entry logged', 3000)
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'alerts', shipmentId] })
    },
    onError: (err, variables) => {
      if (!isCurrentOperation(variables)) return
      setActionError(getApiError(err, 'Failed to update alert').message)
    },
    onSettled: finishOperation,
  })

  const handleRefreshAll = () => {
    setActionError(null)
    activeShipmentsQuery.refetch()
    historicalShipmentsQuery.refetch()
    capabilitiesQuery.refetch()
    if (selectedShipmentId) {
      readingsQuery.refetch()
      alertsQuery.refetch()
      sessionsQuery.refetch()
    }
  }

  const handleAlertActionSubmit = (e) => {
    e.preventDefault()
    if (!activeAlertModal || !selectedShipmentId) return
    const alertId = activeAlertModal.alert.id || activeAlertModal.alert._id
    triggerMutation(resolveAlertMutation, {
      alertId,
      actionText: correctiveAction,
      shipmentId: selectedShipmentId,
    })
  }

  const hasSimulatePermission = can('sensors:simulate')
  const canSimulateSelected = capabilities?.manual_simulation_available !== false && isSimulateEligible(selectedShipment, hasSimulatePermission)
  const workerSupported = capabilities ? Boolean(capabilities.automatic_simulation_available) : false
  const workerUnavailable = Boolean(capabilities && !capabilities.automatic_simulation_available)
  const backendCapabilitiesError = capabilitiesQuery.isError

  const isMutating = [startSessionMutation, controlSessionMutation, nextReadingMutation,
    acknowledgeAlertMutation, resolveAlertMutation].some(m => m.isPending && m.variables?.view === view)

  const anyTelemetryFetching =
    readingsQuery.isFetching || alertsQuery.isFetching || sessionsQuery.isFetching

  const produceInfo =
    selectedShipment?.produce_type ||
    batchQuery.data?.produce_type ||
    latestReading?.produce_type ||
    null

  const routeInfo = bookingQuery.data
    ? `${bookingQuery.data.pickup_city}, ${bookingQuery.data.pickup_state} → ${bookingQuery.data.destination_city}, ${bookingQuery.data.destination_state}`
    : null

  const sessionStatusLabel = useMemo(() => {
    if (!activeSession) {
      return latestStoppedSession ? 'No active session · Last session: Stopped' : 'No active session'
    }
    if (activeSession.state === 'PAUSED') return 'Paused'
    if (activeSession.state === 'RUNNING') {
      return activeSession.auto_play ? 'Running — Automatic' : 'Running — Manual'
    }
    return activeSession.state
  }, [activeSession, latestStoppedSession])

  const workerStatusBadge = useMemo(() => {
    if (backendCapabilitiesError) {
      return { label: 'Backend unavailable', tone: 'bg-rose-50 text-rose-800 border-rose-200' }
    }
    if (!capabilities) {
      return { label: 'Checking worker…', tone: 'bg-stone-100 text-stone-600 border-stone-200' }
    }
    if (!capabilities.automatic_simulation_available) {
      return { label: 'Worker unavailable', tone: 'bg-amber-50 text-amber-800 border-amber-200' }
    }
    if (activeSession?.auto_error) {
      return { label: 'Session error', tone: 'bg-rose-50 text-rose-800 border-rose-200' }
    }
    if (activeSession?.state === 'PAUSED') {
      return { label: 'Session paused', tone: 'bg-amber-50 text-amber-800 border-amber-200' }
    }
    if (activeSession?.state === 'RUNNING' && activeSession.auto_play) {
      return { label: 'Worker processing normally', tone: 'bg-emerald-50 text-emerald-800 border-emerald-200' }
    }
    if (latestStoppedSession && !activeSession) {
      return { label: 'Session stopped', tone: 'bg-stone-100 text-stone-700 border-stone-200' }
    }
    return { label: 'Auto-play disabled', tone: 'bg-stone-100 text-stone-700 border-stone-200' }
  }, [backendCapabilitiesError, capabilities, activeSession, latestStoppedSession])

  const shipmentsLoading = activeShipmentsQuery.isLoading || historicalShipmentsQuery.isLoading
  const noShipmentsAtAll =
    !shipmentsLoading &&
    !activeShipmentsQuery.isError &&
    !historicalShipmentsQuery.isError &&
    activeOptions.length === 0 &&
    historicalOptions.length === 0

  const noEligibleShipments =
    !shipmentsLoading &&
    !activeShipmentsQuery.isError &&
    activeOptions.length === 0

  const driverUnlinked =
    userRole === ROLES.DRIVER && capabilities?.driver_profile_linked === false

  const hasValidChartPoints = chartData.some(pt => pt.temperature !== null || pt.humidity !== null)

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
      {/* Header */}
      <PageHeader
        breadcrumbs={[
          { label: 'Monitoring', href: '/cold-chain' },
          { label: 'Cold-Chain Telemetry' },
        ]}
        title="Cold-Chain Monitoring & Telemetry"
        description="On-demand and automatic simulated temperature and humidity readings with excursion alerts."
        badge={
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-mono font-medium bg-amber-50 text-amber-800 border border-amber-200">
              <Radio className="h-3 w-3 animate-pulse text-amber-600" />
              SIMULATED DATA
            </span>
            {latestReading?.simulated_delay && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-mono font-medium bg-indigo-50 text-indigo-800 border border-indigo-200">
                <Clock className="h-3 w-3 text-indigo-600" />
                SIMULATED DELAY
              </span>
            )}
          </div>
        }
        actions={
          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={handleRefreshAll}
              disabled={anyTelemetryFetching}
              className="inline-flex items-center gap-2 px-3.5 py-2 text-xs font-mono rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 shadow-xs transition-colors disabled:opacity-60"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${anyTelemetryFetching ? 'animate-spin' : ''}`} />
              <span>Refresh readings</span>
            </button>
          </div>
        }
      />

      {/* Explicit Action / Connection Banners */}
      {actionError && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 text-rose-600 shrink-0" />
            <span>{actionError}</span>
          </div>
          <button
            type="button"
            onClick={() => setActionError(null)}
            className="text-xs font-mono underline shrink-0"
          >
            Dismiss
          </button>
        </div>
      )}

      {successMsg && (
        <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-800 flex items-center gap-3">
          <CheckCircle2 className="h-5 w-5 text-emerald-600 shrink-0" />
          <span>{successMsg}</span>
        </div>
      )}

      {(activeShipmentsQuery.isError || historicalShipmentsQuery.isError) && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 text-rose-600 shrink-0" />
            <span>
              {getApiError(activeShipmentsQuery.error || historicalShipmentsQuery.error, 'Failed to fetch shipments').message}
            </span>
          </div>
          <button
            type="button"
            onClick={() => {
              activeShipmentsQuery.refetch()
              historicalShipmentsQuery.refetch()
            }}
            className="px-3 py-1 rounded-lg border border-rose-200 bg-white text-xs font-mono font-semibold text-rose-700 hover:bg-rose-100"
          >
            Retry shipments
          </button>
        </div>
      )}

      {requestedId && !matchedFromLists && requestedShipmentQuery.isError && (
        <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 text-amber-600 shrink-0" />
            <span>
              Requested shipment ({requestedId}) could not be loaded:{' '}
              {getApiError(requestedShipmentQuery.error, 'Shipment unavailable or unauthorized').message}
            </span>
          </div>
          {(activeOptions[0] || historicalOptions[0]) && (
            <button
              type="button"
              onClick={() => handleSelectShipment(getShipmentCanonicalId(activeOptions[0] || historicalOptions[0]))}
              className="px-3 py-1 rounded-lg border border-amber-300 bg-white text-xs font-mono font-semibold text-amber-900 hover:bg-amber-100 shrink-0"
            >
              Select available shipment
            </button>
          )}
        </div>
      )}

      {driverUnlinked && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900 flex items-start gap-3">
          <AlertTriangle className="h-5 w-5 text-amber-600 shrink-0 mt-0.5" />
          <div>
            <p className="font-semibold">Driver profile not linked</p>
            <p className="text-xs text-amber-800 mt-0.5">
              Your driver account is not yet linked to a fleet driver profile. Ask an administrator or transporter to link your account in Drivers before simulating assigned shipments.
            </p>
          </div>
        </div>
      )}

      {noEligibleShipments && !driverUnlinked && (
        <div className="rounded-xl border border-stone-200 bg-stone-50/90 p-4 text-sm text-stone-700 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <p className="font-semibold text-stone-900">No in-transit shipments available.</p>
            <p className="text-xs text-stone-600 mt-0.5">
              Load and dispatch a shipment, then start transit before generating simulated telemetry.
            </p>
          </div>
          <Link
            to="/shipments"
            className="inline-flex items-center justify-center px-3.5 py-2 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white text-xs font-mono font-semibold shrink-0"
          >
            Go to Shipments &rarr;
          </Link>
        </div>
      )}

      {/* A. Shipment Information */}
      <section aria-label="Shipment information" className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
          <div className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center gap-3 min-w-0 max-w-full flex-1 sm:basis-[26rem]">
            <label htmlFor="cold-chain-shipment-select" className="text-xs font-mono font-semibold uppercase text-stone-500 shrink-0">
              Select Active Shipment:
            </label>
            <select
              id="cold-chain-shipment-select"
              value={selectedShipmentId}
              onChange={(e) => handleSelectShipment(e.target.value)}
              disabled={shipmentsLoading && activeOptions.length === 0 && historicalOptions.length === 0}
              className="glass-control border border-stone-200 rounded-lg px-3 py-2 text-sm text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634] w-full sm:flex-1 sm:min-w-[14rem] sm:max-w-sm min-w-0 font-mono"
            >
              {shipmentsLoading && activeOptions.length === 0 && historicalOptions.length === 0 ? (
                <option value="">Loading shipments…</option>
              ) : noShipmentsAtAll ? (
                <option value="">No authorized shipments found</option>
              ) : (
                <>
                  {!selectedShipmentId && <option value="">Choose a shipment…</option>}
                  {activeOptions.length > 0 && (
                    <optgroup label="Active shipments — simulation available">
                      {activeOptions.map((s) => {
                        const id = getShipmentCanonicalId(s)
                        return (
                          <option key={id} value={id}>
                            {getShipmentPublicLabel(s)} — {s.status}
                          </option>
                        )
                      })}
                    </optgroup>
                  )}
                  {historicalOptions.length > 0 && (
                    <optgroup label="Historical shipments — monitoring only">
                      {historicalOptions.map((s) => {
                        const id = getShipmentCanonicalId(s)
                        return (
                          <option key={id} value={id}>
                            {getShipmentPublicLabel(s)} — {s.status}
                          </option>
                        )
                      })}
                    </optgroup>
                  )}
                </>
              )}
            </select>

            {/* Bounded historical pagination */}
            {(historyPage > 1 || rawHistoricalList.length === 20) && (
              <div className="flex items-center gap-1.5 text-xs font-mono shrink-0">
                <button
                  type="button"
                  disabled={historyPage <= 1 || historicalShipmentsQuery.isFetching}
                  onClick={() => setHistoryPage(p => Math.max(1, p - 1))}
                  className="px-2 py-1 rounded border border-stone-200 glass-control disabled:opacity-40"
                >
                  Prev
                </button>
                <span className="text-stone-500">Page {historyPage}</span>
                <button
                  type="button"
                  disabled={rawHistoricalList.length < 20 || historicalShipmentsQuery.isFetching}
                  onClick={() => setHistoryPage(p => p + 1)}
                  className="px-2 py-1 rounded border border-stone-200 glass-control disabled:opacity-40"
                >
                  Next
                </button>
              </div>
            )}
          </div>

          {selectedShipment && (
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 text-xs font-mono text-stone-600 min-w-0 max-w-full">
              <span className="font-bold text-stone-900 shrink-0">
                {getShipmentPublicLabel(selectedShipment)}
              </span>
              <StatusBadge status={selectedShipment.status} />
              <span
                className={`px-2 py-0.5 rounded border text-[11px] font-semibold shrink-0 ${
                  canSimulateSelected
                    ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
                    : 'bg-stone-100 text-stone-700 border-stone-200'
                }`}
              >
                {selectedShipment.status === 'IN_TRANSIT'
                  ? hasSimulatePermission
                    ? 'Simulation eligible'
                    : 'Read-only monitoring'
                  : 'Monitoring only'}
              </span>
              {produceInfo && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-50 text-amber-900 border border-amber-200 shrink-0">
                  <Package className="h-3 w-3" />
                  {produceInfo}
                </span>
              )}
              {routeInfo && (
                <span className="inline-flex items-center gap-1 font-sans text-stone-700 min-w-0 max-w-full">
                  <MapPin className="h-3.5 w-3.5 text-[#244634] shrink-0" />
                  <span className="break-words">{routeInfo}</span>
                </span>
              )}
              <Link
                to={`/shipments/${selectedShipmentId}`}
                className="text-[#244634] hover:underline font-semibold shrink-0 whitespace-nowrap"
              >
                View Shipment &rarr;
              </Link>
            </div>
          )}
        </div>
      </section>

      {/* B. Simulation Configuration */}
      <section aria-label="Simulation configuration" className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center justify-between gap-2 pb-3 border-b border-stone-100">
          <div className="flex items-center gap-2 min-w-0">
            <Activity className="h-4 w-4 text-[#244634] shrink-0" />
            <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 font-mono">
              Simulated Telemetry Generator Controls
            </h2>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs font-mono min-w-0">
            <span className={`px-2.5 py-0.5 rounded-full border font-semibold ${workerStatusBadge.tone}`}>
              {workerStatusBadge.label}
            </span>
            <span className="px-2.5 py-0.5 rounded-full border border-stone-200 bg-white text-stone-700">
              {sessionStatusLabel}
            </span>
          </div>
        </div>

        {/* Independent session query error banner */}
        {sessionsQuery.isError && selectedShipmentId && (
          <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
            <span>
              Failed to load simulation session state: {getApiError(sessionsQuery.error, 'Session request failed').message}
            </span>
            <button
              type="button"
              onClick={() => sessionsQuery.refetch()}
              className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
            >
              Retry session
            </button>
          </div>
        )}

        {activeSession?.auto_error && (
          <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
            <span>Auto-play stopped: {activeSession.auto_error}</span>
            {canSimulateSelected && activeSession.state === 'RUNNING' && !activeSession.auto_play && workerSupported && (
              <button
                type="button"
                disabled={isMutating}
                onClick={() =>
                  triggerMutation(controlSessionMutation, {
                    shipmentId: selectedShipmentId,
                    simulationId: activeSession.simulation_id,
                    action: 'auto-start',
                  })
                }
                className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
              >
                Retry auto-play
              </button>
            )}
          </div>
        )}

        {workerUnavailable && (
          <div className="rounded-xl border border-amber-200 bg-amber-50/80 p-3 text-xs text-amber-900">
            Automatic background playback is currently unavailable ({capabilities?.transactions_supported === false ? 'MongoDB replica-set transactions are disabled' : 'simulation worker is not running'}). {capabilities?.manual_simulation_available && 'Manual reading simulation remains available.'}
          </div>
        )}

        {hasSimulatePermission ? (
          <>
            {selectedShipment && selectedShipment.status !== 'IN_TRANSIT' && (
              <p className="text-xs text-stone-600 bg-stone-50 border border-stone-200 rounded-lg px-3 py-2">
                Simulation controls are disabled because shipment <strong>{getShipmentPublicLabel(selectedShipment)}</strong> is in <strong>{selectedShipment.status}</strong> status (monitoring only).
              </p>
            )}

            <div className="grid grid-cols-1 md:grid-cols-12 gap-4 items-end">
              {/* Scenario Selector */}
              <div className="md:col-span-4">
                <label htmlFor="simulation-scenario-select" className="block text-xs font-mono uppercase text-stone-600 font-semibold mb-1.5">
                  Simulation Scenario Profile
                </label>
                <select
                  id="simulation-scenario-select"
                  value={displayedScenario}
                  onChange={(e) => setDraftScenario(e.target.value)}
                  disabled={Boolean(activeSession) || !canSimulateSelected}
                  className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-sm text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634] font-mono disabled:opacity-60"
                >
                  {SCENARIOS.map((sc) => (
                    <option key={sc.value} value={sc.value}>
                      {sc.label}
                    </option>
                  ))}
                </select>
              </div>

              {/* Playback Speed Selector */}
              <div className="md:col-span-2">
                <label htmlFor="playback-speed-select" className="block text-xs font-mono uppercase text-stone-600 font-semibold mb-1.5">
                  Playback speed
                </label>
                <select
                  id="playback-speed-select"
                  value={String(displayedPlaybackSpeed)}
                  disabled={Boolean(activeSession) || !canSimulateSelected}
                  onChange={(e) => setDraftPlaybackSpeed(Number(e.target.value))}
                  className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-sm font-mono disabled:opacity-60"
                >
                  {speedOptions.map(spd => (
                    <option key={spd} value={String(spd)}>
                      {spd}×
                    </option>
                  ))}
                </select>
              </div>

              {/* Execution & Control Actions */}
              <div className="md:col-span-6 flex flex-wrap items-center gap-2">
                {!activeSession ? (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        triggerMutation(startSessionMutation, {
                          shipmentId: selectedShipmentId,
                          scenario: draftScenario,
                          playbackSpeed: draftPlaybackSpeed,
                          autoPlay: false,
                        })
                      }
                      disabled={isMutating || !canSimulateSelected}
                      className="glass-control rounded-lg border border-stone-200 bg-white hover:bg-stone-50 px-3 py-2 text-xs font-mono font-semibold text-stone-900 disabled:opacity-50 inline-flex items-center gap-1.5"
                    >
                      <Play className="h-3.5 w-3.5 text-[#244634]" />
                      <span>{startSessionMutation.isPending && !startSessionMutation.variables?.autoPlay ? 'Starting…' : 'Start manual simulation'}</span>
                    </button>

                    <button
                      type="button"
                      onClick={() =>
                        triggerMutation(startSessionMutation, {
                          shipmentId: selectedShipmentId,
                          scenario: draftScenario,
                          playbackSpeed: draftPlaybackSpeed,
                          autoPlay: true,
                        })
                      }
                      disabled={isMutating || !canSimulateSelected || !workerSupported}
                      title={!workerSupported ? 'Background worker unavailable' : 'Create session and start automatic playback'}
                      className="rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                    >
                      <Radio className="h-3.5 w-3.5" />
                      <span>{startSessionMutation.isPending && startSessionMutation.variables?.autoPlay ? 'Starting…' : 'Start automatic simulation'}</span>
                    </button>
                  </>
                ) : (
                  <>
                    {activeSession.state === 'RUNNING' && (
                      <button
                        type="button"
                        onClick={() =>
                          triggerMutation(controlSessionMutation, {
                            shipmentId: selectedShipmentId,
                            simulationId: activeSession.simulation_id,
                            action: 'pause',
                          })
                        }
                        disabled={isMutating || !canSimulateSelected}
                        className="glass-control rounded-lg border border-stone-200 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                      >
                        <Pause className="h-3.5 w-3.5" />
                        <span>{controlSessionMutation.isPending && controlSessionMutation.variables?.action === 'pause' ? 'Pausing…' : 'Pause'}</span>
                      </button>
                    )}

                    {activeSession.state === 'PAUSED' && (
                      <button
                        type="button"
                        onClick={() =>
                          triggerMutation(controlSessionMutation, {
                            shipmentId: selectedShipmentId,
                            simulationId: activeSession.simulation_id,
                            action: 'resume',
                          })
                        }
                        disabled={isMutating || !canSimulateSelected}
                        className="glass-control rounded-lg border border-stone-200 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                      >
                        <Play className="h-3.5 w-3.5" />
                        <span>{controlSessionMutation.isPending && controlSessionMutation.variables?.action === 'resume' ? 'Resuming…' : 'Resume'}</span>
                      </button>
                    )}

                    <button
                      type="button"
                      onClick={() =>
                        triggerMutation(controlSessionMutation, {
                          shipmentId: selectedShipmentId,
                          simulationId: activeSession.simulation_id,
                          action: 'stop',
                        })
                      }
                      disabled={isMutating || !selectedShipmentId}
                      className="glass-control rounded-lg border border-rose-200 text-rose-800 hover:bg-rose-50 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                    >
                      <Square className="h-3.5 w-3.5" />
                      <span>{controlSessionMutation.isPending && controlSessionMutation.variables?.action === 'stop' ? 'Stopping…' : 'Stop'}</span>
                    </button>

                    {activeSession.state === 'RUNNING' && (
                      <button
                        type="button"
                        onClick={() =>
                          triggerMutation(controlSessionMutation, {
                            shipmentId: selectedShipmentId,
                            simulationId: activeSession.simulation_id,
                            action: activeSession.auto_play ? 'auto-stop' : 'auto-start',
                          })
                        }
                        disabled={isMutating || !canSimulateSelected || (!activeSession.auto_play && !workerSupported)}
                        className="glass-control rounded-lg border border-stone-200 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50"
                      >
                        {activeSession.auto_play ? 'Stop auto-play' : 'Start auto-play'}
                      </button>
                    )}
                  </>
                )}

                {(activeSession?.state === 'RUNNING' && !activeSession.auto_play) && (
                  <button
                    type="button"
                    onClick={() =>
                      triggerMutation(nextReadingMutation, {
                        shipmentId: selectedShipmentId,
                        scenario: displayedScenario,
                        sessionId: activeSession?.simulation_id || null,
                      })
                    }
                    disabled={isMutating || !canSimulateSelected}
                    title="Generate single reading"
                    className="px-3 py-2 rounded-lg bg-stone-100 hover:bg-stone-200 disabled:opacity-50 text-stone-700 border border-stone-200 text-xs font-mono font-semibold uppercase flex items-center gap-1.5 transition-colors"
                  >
                    <FastForward className="h-3.5 w-3.5" />
                    <span>{nextReadingMutation.isPending ? 'Simulating…' : 'Simulate reading'}</span>
                  </button>
                )}
              </div>
            </div>

            {/* Authoritative session details line */}
            <div className="flex flex-wrap items-center gap-4 text-xs font-mono text-stone-600 pt-1">
              {activeSession ? (
                <>
                  <span>Session: <strong className="text-stone-900">{activeSession.simulation_id}</strong></span>
                  <span>Scenario: <strong className="text-stone-900">{activeSession.scenario}</strong></span>
                  <span>Sequence: <strong className="text-stone-900">{activeSession.sequence}</strong> readings</span>
                  <span>Elapsed: <strong className="text-stone-900">{activeSession.simulated_elapsed_seconds}s</strong> simulated</span>
                  <span>Mode: <strong className="text-stone-900">{activeSession.auto_play ? `Automatic (${activeSession.playback_speed}×)` : `Manual (${activeSession.playback_speed}×)`}</strong></span>
                </>
              ) : latestStoppedSession ? (
                <span>
                  Last session ({latestStoppedSession.simulation_id}) — <strong>Stopped</strong> ({latestStoppedSession.scenario} · {latestStoppedSession.sequence} readings · {latestStoppedSession.simulated_elapsed_seconds}s simulated)
                </span>
              ) : (
                <span>Configure scenario and playback speed, then start manual or automatic simulation.</span>
              )}
            </div>
          </>
        ) : (
          <div className="text-xs font-mono text-stone-600 flex flex-wrap items-center gap-4">
            <span>Read-only monitoring view ({userRole || 'Viewer'}).</span>
            {activeSession && (
              <span>
                Active session: <strong>{activeSession.scenario}</strong> · {sessionStatusLabel} · {activeSession.sequence} readings · {activeSession.simulated_elapsed_seconds}s simulated
              </span>
            )}
          </div>
        )}
      </section>

      {/* C. Telemetry Metric Cards */}
      <section aria-label="Telemetry summary" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {/* Temperature Card */}
        <div className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 text-stone-500 text-xs font-mono uppercase mb-2">
            <span className="flex items-center gap-1.5 font-semibold">
              <Thermometer className="h-4 w-4 text-[#244634]" />
              {activeSession?.monitoring_mode === 'ENVIRONMENTAL' ? 'Environmental temperature' : 'Temperature'}
            </span>
            {latestReading?.status && (
              <span
                className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                  latestReading.status === 'NORMAL'
                    ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                    : latestReading.status === 'WARNING'
                    ? 'bg-amber-50 text-amber-800 border border-amber-200'
                    : 'bg-rose-50 text-rose-800 border border-rose-200 animate-pulse'
                }`}
              >
                {latestReading.status}
              </span>
            )}
          </div>
          <div className="text-2xl font-bold font-mono text-stone-900">
            {formatMetricNumber(latestReading?.temperature, '°C')}
          </div>
          <div className="text-xs text-stone-500 mt-1 font-sans">
            Target range: {formatThresholdRange(tempMin, tempMax, '°C')}
          </div>
        </div>

        {/* Humidity Card */}
        <div className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 text-stone-500 text-xs font-mono uppercase mb-2">
            <span className="flex items-center gap-1.5 font-semibold">
              <Droplets className="h-4 w-4 text-emerald-700" />
              Relative Humidity
            </span>
            <span className="text-[10px] text-stone-400">RH %</span>
          </div>
          <div className="text-2xl font-bold font-mono text-stone-900">
            {formatMetricNumber(latestReading?.humidity, '%')}
          </div>
          <div className="text-xs text-stone-500 mt-1 font-sans">
            Target range: {formatThresholdRange(humMin, humMax, '%')}
          </div>
        </div>

        {/* Readings & Session Sequence Card */}
        <div className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 text-stone-500 text-xs font-mono uppercase mb-2">
            <span className="flex items-center gap-1.5 font-semibold">
              <Activity className="h-4 w-4 text-purple-700" />
              Readings Logged
            </span>
            <span className="text-[10px] text-stone-400">Recent window</span>
          </div>
          <div className="text-2xl font-bold font-mono text-stone-900">
            {readings.length}
          </div>
          <div className="text-xs text-stone-500 mt-1 font-sans space-y-0.5">
            <div>
              Session sequence: {activeSession?.sequence ?? latestStoppedSession?.sequence ?? 0}
            </div>
            <div>
              Latest: {latestReading?.timestamp ? formatTelemetryTime(latestReading.timestamp, '—') : '—'}
            </div>
          </div>
        </div>

        {/* Active Alerts Card */}
        <div className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2 text-stone-500 text-xs font-mono uppercase mb-2">
            <span className="flex items-center gap-1.5 font-semibold">
              <ShieldAlert className="h-4 w-4 text-rose-600" />
              Active Excursions
            </span>
            <span className="text-[10px] text-stone-400 font-mono">Ledger-Backed</span>
          </div>
          <div className="text-2xl font-bold font-mono text-rose-700">
            {Number.isFinite(alertsQuery.data?.activeCount) ? alertsQuery.data.activeCount : alerts.filter(a => a.status === 'ACTIVE').length}
          </div>
          <div className="text-xs text-stone-500 mt-1 font-sans">
            Total recorded: {alerts.length}
          </div>
        </div>
      </section>

      {/* D. Telemetry Chart */}
      <section aria-label="Telemetry chart" className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-4 pb-3 border-b border-stone-100">
          <div>
            <h2 className="text-base font-semibold text-stone-900 flex items-center gap-2">
              <Activity className="h-4 w-4 text-[#244634]" />
              Simulated Sensor Readings (Temperature &amp; Humidity)
            </h2>
            <p className="text-xs text-stone-500 mt-0.5">
              Simulated telemetry against produce handling envelopes
            </p>
          </div>
          <div className="flex items-center gap-4 text-xs font-mono">
            <span className="flex items-center gap-1.5 text-cyan-700 font-semibold">
              <span className="h-2 w-2 rounded-full bg-cyan-600 inline-block" /> Temp (°C)
            </span>
            <span className="flex items-center gap-1.5 text-emerald-700 font-semibold">
              <span className="h-2 w-2 rounded-full bg-emerald-600 inline-block" /> Humidity (%)
            </span>
          </div>
        </div>

        {capabilities?.manual_simulation_available === false && <p>Simulation requires transaction support and an eligible operator account.</p>}
        {activeSession?.started_at && <p>Session started {new Date(activeSession.started_at).toLocaleString()}</p>}
        <label>Telemetry history <select className="max-w-full" value={historySession} onChange={e => { setHistorySession(e.target.value); setReadingPage(1) }}>
          <option value="current">Current session</option><option value="all">All shipment readings</option>
          {parsedSessions.sessions.map(session => <option key={session.simulation_id} value={session.simulation_id}>{session.scenario} · {session.simulation_id}</option>)}
        </select></label>
        <button disabled={readingPage === 1} onClick={() => setReadingPage(p => p - 1)}>Previous readings</button>
        <button disabled={readings.length < 60} onClick={() => setReadingPage(p => p + 1)}>Older readings</button>
        {latestReading && <p>{latestReading.simulation_id || 'Historical reading without a session'} · {latestReading.scenario} · Sequence {latestReading.sequence} · {latestReading.execution_mode || 'Historical mode unspecified'}</p>}
        {readingsQuery.isError && (
          <div role="alert" className="mb-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
            <span>
              Failed to refresh sensor readings: {getApiError(readingsQuery.error, 'Readings request failed').message}
              {readings.length > 0 ? ' (showing last loaded telemetry)' : ''}
            </span>
            <button
              type="button"
              onClick={() => readingsQuery.refetch()}
              className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
            >
              Retry readings
            </button>
          </div>
        )}

        {parsedReadings.malformed && (
          <div role="status" className="mb-4 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
            Some telemetry records contained missing or non-numeric fields and are shown as unavailable points.
          </div>
        )}

        {(sessionsQuery.isPending || readingsQuery.isLoading) && readings.length === 0 ? (
          <div className="h-72 flex flex-col items-center justify-center text-stone-500 border border-dashed border-stone-200 rounded-xl">
            <RefreshCw className="h-6 w-6 animate-spin text-stone-400 mb-2" />
            <p className="text-xs font-mono">Loading sensor telemetry…</p>
          </div>
        ) : readingsQuery.isError && readings.length === 0 ? (
          <div className="h-72 flex flex-col items-center justify-center text-rose-700 border border-dashed border-rose-200 bg-rose-50/30 rounded-xl">
            <AlertTriangle className="h-7 w-7 text-rose-500 mb-2" />
            <p className="text-sm font-mono">Unable to load sensor readings</p>
          </div>
        ) : chartData.length === 0 ? (
          <div className="h-72 flex flex-col items-center justify-center text-stone-400 border border-dashed border-stone-200 rounded-xl">
            <Radio className="h-8 w-8 text-stone-300 mb-2" />
            <p className="text-sm font-mono text-stone-600">No readings generated yet for this shipment</p>
            <p className="text-xs text-stone-400 mt-1 font-sans">
              Select an in-transit shipment and start a manual or automatic simulation to generate sensor data.
            </p>
          </div>
        ) : new Set(readings.map(r => r.simulation_id || r.scenario || 'historical')).size > 1 ? (
          <div className="overflow-x-auto"><table><thead><tr><th>Session</th><th>Scenario</th><th>Sequence</th><th>Temperature °C</th><th>Humidity %</th></tr></thead>
            <tbody>{readings.map(r => <tr key={r.id || r.reading_id}><td>{r.simulation_id || 'Historical'}</td><td>{r.scenario}</td><td>{r.sequence}</td><td>{r.temperature}</td><td>{r.humidity}</td></tr>)}</tbody></table></div>
        ) : !hasValidChartPoints ? (
          <div className="h-72 flex flex-col items-center justify-center text-amber-800 border border-dashed border-amber-200 bg-amber-50/40 rounded-xl p-6 text-center">
            <AlertTriangle className="h-7 w-7 text-amber-600 mb-2" />
            <p className="text-sm font-mono">Telemetry records contain no valid numeric sensor values to plot</p>
          </div>
        ) : (
          <ChartErrorBoundary resetKey={selectedShipmentId}>
            <div className="h-80 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chartData} margin={{ top: 10, right: 30, left: 0, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                  <XAxis
                    dataKey="time"
                    stroke="#94a3b8"
                    fontSize={11}
                    fontFamily="monospace"
                    tickLine={false}
                  />
                  <YAxis
                    yAxisId="temp"
                    stroke="#0284c7"
                    fontSize={11}
                    fontFamily="monospace"
                    domain={[-5, 35]}
                    tickFormatter={(v) => `${v}°C`}
                  />
                  <YAxis
                    yAxisId="humidity"
                    orientation="right"
                    stroke="#16a34a"
                    fontSize={11}
                    fontFamily="monospace"
                    domain={[0, 100]}
                    tickFormatter={(v) => `${v}%`}
                  />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: '#ffffff',
                      borderColor: '#e2e8f0',
                      borderRadius: '0.75rem',
                      color: '#0f172a',
                      fontFamily: 'monospace',
                      fontSize: '12px',
                      boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                    }}
                  />
                  <Legend />
                  {tempMax !== null && (
                    <ReferenceLine
                      yAxisId="temp"
                      y={tempMax}
                      stroke="#ef4444"
                      strokeDasharray="4 4"
                      label={{ value: `Safe maximum (${tempMax}°C)`, fill: '#ef4444', fontSize: 10, position: 'top' }}
                    />
                  )}
                  {tempMin !== null && (
                    <ReferenceLine
                      yAxisId="temp"
                      y={tempMin}
                      stroke="#3b82f6"
                      strokeDasharray="4 4"
                      label={{ value: `Safe minimum (${tempMin}°C)`, fill: '#3b82f6', fontSize: 10, position: 'bottom' }}
                    />
                  )}
                  <Line
                    yAxisId="temp"
                    type="monotone"
                    dataKey="temperature"
                    name="Temperature (°C)"
                    stroke="#0284c7"
                    strokeWidth={2}
                    dot={{ r: 2, fill: '#0284c7' }}
                    activeDot={{ r: 5 }}
                    connectNulls={false}
                    isAnimationActive={false}
                  />
                  <Line
                    yAxisId="humidity"
                    type="monotone"
                    dataKey="humidity"
                    name="Humidity (%)"
                    stroke="#16a34a"
                    strokeWidth={2}
                    dot={{ r: 2, fill: '#16a34a' }}
                    activeDot={{ r: 5 }}
                    connectNulls={false}
                    isAnimationActive={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </ChartErrorBoundary>
        )}
      </section>

      {/* E. Sensor SLA Excursion Alerts Section */}
      <section aria-label="Sensor excursion alerts" className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
        <div className="flex items-center justify-between mb-4 pb-3 border-b border-stone-100">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-amber-600" />
            <h2 className="text-base font-semibold text-stone-900">
              SLA Breach &amp; Sensor Excursion Log
            </h2>
          </div>
          <span className="text-xs font-mono text-stone-500 font-medium">
            {alerts.length} incidents recorded
          </span>
        </div>

        <label>Alert history <select value={alertStatus} onChange={e => { setAlertStatus(e.target.value); setAlertPage(1) }}><option value="ACTIVE">Active</option><option value="RESOLVED">Resolved</option></select></label>
        <button disabled={alertPage === 1} onClick={() => setAlertPage(p => p - 1)}>Previous alerts</button>
        <button disabled={alerts.length < 20} onClick={() => setAlertPage(p => p + 1)}>Older alerts</button>
        {alertsQuery.isError && (
          <div role="alert" className="mb-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
            <span>
              Failed to refresh sensor alerts: {getApiError(alertsQuery.error, 'Alerts request failed').message}
              {alerts.length > 0 ? ' (showing last loaded alerts)' : ''}
            </span>
            <button
              type="button"
              onClick={() => alertsQuery.refetch()}
              className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
            >
              Retry alerts
            </button>
          </div>
        )}

        {alertsQuery.isLoading && alerts.length === 0 ? (
          <div className="py-8 text-center text-stone-500 text-xs font-mono border border-dashed border-stone-200 rounded-xl">
            Loading sensor excursion alerts…
          </div>
        ) : alertsQuery.isError && alerts.length === 0 ? (
          <div className="py-8 text-center text-rose-700 text-xs font-mono border border-dashed border-rose-200 bg-rose-50/30 rounded-xl">
            Unable to load sensor alerts for this shipment.
          </div>
        ) : alerts.length === 0 ? (
          <div className="py-8 text-center text-stone-500 text-xs font-mono border border-dashed border-stone-200 rounded-xl">
            No temperature or humidity excursions detected for this shipment. All parameters within SLA envelopes.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="glass-data w-full text-left text-xs font-mono">
              <thead>
                <tr className="border-b border-stone-200 text-stone-500 uppercase bg-stone-50/75">
                  <th className="py-2.5 px-3 font-semibold">Time</th>
                  <th className="py-2.5 px-3 font-semibold">Type</th>
                  <th className="py-2.5 px-3 font-semibold">Severity</th>
                  <th className="py-2.5 px-3 font-semibold">Observed / Safe Range</th>
                  <th className="py-2.5 px-3 font-semibold">Status / Audit</th>
                  <th className="py-2.5 px-3 text-right font-semibold">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100 text-stone-700">
                {alerts.map((alert) => {
                  const alertId = alert.id || alert._id
                  const isCritical = alert.severity === 'CRITICAL'
                  const isWarning = alert.severity === 'WARNING' || alert.severity === 'HIGH'
                  const unit = alert.alert_type === 'TEMPERATURE' ? '°C' : alert.alert_type === 'HUMIDITY' ? '%' : ''
                  const observedText = formatMetricNumber(alert.latest_observed_value ?? alert.observed_value, unit)
                  const safeRangeText = formatThresholdRange(alert.configured_min, alert.configured_max, unit)
                  return (
                    <tr key={alertId} className="hover:bg-stone-50/75 transition-colors">
                      <td className="py-3 px-3 text-stone-500 whitespace-nowrap">
                        {formatDate(alert.created_at)}
                      </td>
                      <td className="py-3 px-3 font-semibold text-stone-900">
                        {alert.alert_type}
                      </td>
                      <td className="py-3 px-3">
                        <span
                          className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                            isCritical
                              ? 'bg-rose-50 text-rose-800 border border-rose-200'
                              : isWarning
                              ? 'bg-amber-50 text-amber-800 border border-amber-200'
                              : 'bg-yellow-50 text-yellow-800 border border-yellow-200'
                          }`}
                        >
                          {alert.severity}
                        </span>
                      </td>
                      <td className="py-3 px-3 font-sans">
                        <div className="font-mono text-stone-900 font-semibold">
                          Observed: {observedText}
                        </div>
                        <div className="text-[11px] text-stone-500 font-mono">
                          Safe range: {safeRangeText}
                        </div>
                        {alert.message && (
                          <div className="text-[11px] text-stone-600 mt-0.5">{alert.message}</div>
                        )}
                      </td>
                      <td className="py-3 px-3">
                        <div className="flex flex-col gap-0.5">
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-medium w-fit ${
                              alert.status === 'ACTIVE'
                                ? 'bg-rose-50 text-rose-800 border border-rose-200'
                                : 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                            }`}
                          >
                            {alert.status}
                          </span>
                          {alert.acknowledged_at && (
                            <span className="text-[10px] text-amber-700 font-sans">
                              Ack: {alert.acknowledged_by ? `by ${alert.acknowledged_by}` : 'yes'}
                            </span>
                          )}
                          {alert.resolved_at && (
                            <span className="text-[10px] text-emerald-700 font-sans max-w-xs break-words" title={alert.corrective_action}>
                              Resolved: {alert.corrective_action || 'yes'}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-3 text-right space-x-2 whitespace-nowrap">
                        {can('alerts:acknowledge') && alert.status === 'ACTIVE' && !alert.acknowledged_at && (
                          <button
                            type="button"
                            disabled={isMutating}
                            onClick={() =>
                              triggerMutation(acknowledgeAlertMutation, {
                                alertId,
                                shipmentId: selectedShipmentId,
                              })
                            }
                            className="glass-control rounded-lg border px-2 py-1 text-xs disabled:opacity-50"
                          >
                            Acknowledge
                          </button>
                        )}

                        {can('alerts:resolve') && alert.status !== 'RESOLVED' && (
                          <button
                            type="button"
                            disabled={isMutating}
                            onClick={() => {
                              setActiveAlertModal({ alert, mode: 'resolve' })
                              setCorrectiveAction('')
                            }}
                            className="px-2.5 py-1 rounded bg-emerald-50 hover:bg-emerald-100 text-emerald-800 border border-emerald-200 transition-colors disabled:opacity-50"
                          >
                            Resolve
                          </button>
                        )}
                        {alert.status === 'RESOLVED' && (
                          <span className="text-stone-400 text-[11px] font-sans">Resolved</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Resolve Modal */}
      <Dialog open={!!activeAlertModal} onOpenChange={value => { if (!value) setActiveAlertModal(null) }}>
        <DialogContent showCloseButton={false} aria-label="Resolve Sensor Excursion" className="w-full max-w-md rounded-2xl border border-stone-200 glass-dialog p-6 shadow-xl">
          <h3 className="text-lg font-bold text-stone-900 mb-1">
            Resolve Sensor Excursion
          </h3>
          <p className="text-xs text-stone-500 mb-4 font-sans">
            {activeAlertModal?.alert.message || 'SLA threshold breach detected.'}
          </p>

          <form onSubmit={handleAlertActionSubmit} className="space-y-4">
            <div>
              <label htmlFor="corrective-action-input" className="block text-xs font-mono uppercase text-stone-600 font-semibold mb-1.5">
                Corrective Action Taken / Notes:
              </label>
              <textarea
                id="corrective-action-input"
                rows={3}
                value={correctiveAction}
                onChange={(e) => setCorrectiveAction(e.target.value)}
                placeholder="e.g. Reefer setpoint adjusted to 10°C and verified."
                className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-sm text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634] font-sans"
                required
              />
            </div>

            <div className="flex items-center justify-end gap-3 pt-2 border-t border-stone-100">
              <button
                type="button"
                onClick={() => setActiveAlertModal(null)}
                className="px-4 py-2 rounded-lg border border-stone-200 glass-control hover:bg-stone-50 text-stone-700 text-xs font-mono uppercase transition-colors"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={resolveAlertMutation.isPending}
                className="px-4 py-2 rounded-lg bg-[#244634] hover:bg-[#1b3527] disabled:opacity-50 text-white text-xs font-mono font-semibold uppercase tracking-wider transition-all"
              >
                {resolveAlertMutation.isPending ? 'Submitting...' : 'Confirm Action'}
              </button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  )
}
