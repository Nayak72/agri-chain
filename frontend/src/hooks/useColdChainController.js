import { useState, useEffect, useMemo, useRef } from 'react'
import { useSearchParams, useLocation } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { tokenStore } from '../api/client'
import { sensorsApi } from '../api/monitoring.api'
import { shipmentsApi, freightBookingsApi } from '../api/commerce.api'
import { batchesApi } from '../api/agriculture.api'
import { getApiError } from '../utils'
import { ROLES, normalizeRole } from '../constants/roles'
import {
  validNumber,
  extractArrayPayload,
  normalizeReadings,
  buildChartData,
  normalizeAlerts,
  normalizeSessions,
} from '../utils/telemetry'
import { useAuth } from '../context/AuthContext'

export const SCENARIOS = [
  { value: 'NORMAL', label: 'Normal' },
  { value: 'TRANSIT_DELAY', label: 'Transit delay (extended journey, normal specs)' },
  { value: 'TEMP_EXCURSION', label: 'Temperature excursion' },
  { value: 'HUMIDITY_EXCURSION', label: 'Humidity excursion' },
  { value: 'DOOR_OPEN_EVENT', label: 'Door-open disturbance' },
  { value: 'REFRIGERATION_FAILURE', label: 'Refrigeration failure' },
  { value: 'RECOVERY_AFTER_EXCURSION', label: 'Recovery after excursion' },
]

export const PLAYBACK_SPEEDS = [1, 5, 10, 60]
const BOOKING_VIEW_ROLES = [ROLES.ADMIN, ROLES.TRANSPORTER, ROLES.BUYER, ROLES.FARMER]
const BATCH_VIEW_ROLES = [ROLES.ADMIN, ROLES.FARMER, ROLES.WAREHOUSE_MANAGER, ROLES.BUYER]

export function getShipmentCanonicalId(shipment) {
  if (!shipment || typeof shipment !== 'object') return ''
  return shipment.id || shipment._id || shipment.shipment_id || ''
}

export function getShipmentPublicLabel(shipment) {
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

export function useColdChainController() {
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
    mutation.mutate({
      ...variables,
      view: operation.view,
      operationId: operation.id,
      generation: tokenStore.generation(),
    })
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

  const activeShipmentsQuery = useQuery({
    queryKey: ['cold-chain', 'active-shipments', user?.id, 1],
    queryFn: async ({ signal }) => {
      const res = await shipmentsApi.list({ page: 1, page_size: 50, status: 'IN_TRANSIT' }, { signal })
      return extractArrayPayload(res.data).items
    },
    staleTime: 20_000,
    retry: isQueryRetryable,
  })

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
    return items.filter((s) => s && typeof s === 'object' && s.status === 'IN_TRANSIT')
  }, [activeShipmentsQuery.data])

  const rawHistoricalList = useMemo(
    () => (Array.isArray(historicalShipmentsQuery.data) ? historicalShipmentsQuery.data : []),
    [historicalShipmentsQuery.data]
  )

  const historicalShipments = useMemo(() => {
    const activeIds = new Set(activeShipments.map(getShipmentCanonicalId))
    return rawHistoricalList.filter(
      (s) => s && typeof s === 'object' && s.status !== 'IN_TRANSIT' && !activeIds.has(getShipmentCanonicalId(s))
    )
  }, [rawHistoricalList, activeShipments])

  const matchedFromLists = useMemo(() => {
    if (!requestedId) return null
    return (
      activeShipments.find((s) => matchesShipmentIdentifier(s, requestedId)) ||
      historicalShipments.find((s) => matchesShipmentIdentifier(s, requestedId)) ||
      rawHistoricalList.find((s) => matchesShipmentIdentifier(s, requestedId)) ||
      null
    )
  }, [requestedId, activeShipments, historicalShipments, rawHistoricalList])

  const listResolutionSettled =
    (!activeShipmentsQuery.isPending || activeShipmentsQuery.isError) &&
    (!historicalShipmentsQuery.isPending || historicalShipmentsQuery.isError)

  const requestedShipmentQuery = useQuery({
    queryKey: ['cold-chain', 'shipment', requestedId, user?.id],
    queryFn: async ({ signal }) => {
      const res = await shipmentsApi.get(requestedId, { signal })
      return res.data
    },
    enabled: Boolean(requestedId && listResolutionSettled),
    initialData: matchedFromLists || undefined,
    refetchInterval: (query) =>
      ['DELIVERED', 'PARTIALLY_DELIVERED', 'DELIVERY_REJECTED', 'CANCELLED'].includes(query.state.data?.status)
        ? false
        : 12_000,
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

  useEffect(() => {
    if (!selectedShipmentId) return
    if (searchParams.get('shipmentId') === selectedShipmentId) return
    setSearchParams(
      (prev) => {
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
      (prev) => {
        const next = new URLSearchParams(prev)
        if (nextId) next.set('shipmentId', nextId)
        else next.delete('shipmentId')
        return next
      },
      { replace: false }
    )
  }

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

  const capabilitiesQuery = useQuery({
    queryKey: ['cold-chain', 'capabilities', user?.id],
    queryFn: async ({ signal }) => (await sensorsApi.capabilities({ signal })).data,
    staleTime: 15_000,
    retry: isQueryRetryable,
    refetchInterval: 30_000,
  })

  const capabilities = capabilitiesQuery.data || null

  const sessionsQuery = useQuery({
    queryKey: ['cold-chain', 'sessions', selectedShipmentId],
    queryFn: async ({ signal }) => (await sensorsApi.sessions(selectedShipmentId, { signal })).data,
    enabled: Boolean(selectedShipmentId),
    staleTime: 5_000,
    retry: isQueryRetryable,
    refetchInterval: (query) => {
      const parsed = normalizeSessions(query.state.data || [])
      const current = parsed.sessions.find((s) => s.state === 'RUNNING' || s.state === 'PAUSED')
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
    () => parsedSessions.sessions.find((s) => s.state === 'RUNNING' || s.state === 'PAUSED') || null,
    [parsedSessions.sessions]
  )

  const latestStoppedSession = useMemo(
    () => (!activeSession ? parsedSessions.sessions.find((s) => s.state === 'STOPPED') || null : null),
    [activeSession, parsedSessions.sessions]
  )

  useEffect(() => {
    const prevId = prevActiveSessionIdRef.current
    const currentId = activeSession?.simulation_id || null
    if (
      prevId &&
      !currentId &&
      latestStoppedSession?.simulation_id === prevId &&
      latestStoppedSession?.stop_reason === 'SHIPMENT_NO_LONGER_IN_TRANSIT'
    ) {
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'active-shipments'] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'historical-shipments'] })
      if (selectedShipmentId) {
        queryClient.invalidateQueries({ queryKey: ['cold-chain', 'shipment', selectedShipmentId] })
      }
    }
    prevActiveSessionIdRef.current = currentId
  }, [
    activeSession?.simulation_id,
    latestStoppedSession?.simulation_id,
    latestStoppedSession?.stop_reason,
    queryClient,
    selectedShipmentId,
  ])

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

  const view = JSON.stringify([user?.id, selectedShipmentId])
  viewRef.current = view
  const filterSession =
    historySession === 'current' ? activeSession?.simulation_id : historySession === 'all' ? null : historySession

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
      const res = await sensorsApi.readings(
        selectedShipmentId,
        { page_size: 60, page: readingPage, ...(filterSession ? { simulation_id: filterSession } : {}) },
        { signal }
      )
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

  const alertsQuery = useQuery({
    queryKey: ['cold-chain', 'alerts', selectedShipmentId, alertStatus, alertPage],
    queryFn: async ({ signal }) => {
      const res = await sensorsApi.alerts(
        selectedShipmentId,
        { page_size: 20, status: alertStatus, page: alertPage },
        { signal }
      )
      return { items: res.data, activeCount: Number(res.headers?.['x-active-count'] ?? NaN) }
    },
    enabled: Boolean(selectedShipmentId),
    staleTime: 5_000,
    retry: isQueryRetryable,
    refetchInterval: adaptivePollingMs,
  })

  const bookingQuery = useQuery({
    queryKey: ['cold-chain', 'booking', selectedShipment?.booking_id],
    queryFn: ({ signal }) => freightBookingsApi.get(selectedShipment.booking_id, { signal }).then((r) => r.data),
    enabled: Boolean(selectedShipment?.booking_id && BOOKING_VIEW_ROLES.includes(userRole)),
    staleTime: 60_000,
    retry: false,
  })

  const firstBatchId = selectedShipment?.batch_ids?.[0] || ''
  const batchQuery = useQuery({
    queryKey: ['cold-chain', 'batch', firstBatchId],
    queryFn: ({ signal }) => batchesApi.get(firstBatchId, { signal }).then((r) => r.data),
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

  const isCurrentOperation = (variables) =>
    variables.generation === tokenStore.generation() &&
    variables.view === viewRef.current &&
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

  const finishOperation = (_, __, variables) => {
    if (inFlightMutationRef.current?.id === variables.operationId) inFlightMutationRef.current = null
  }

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
      queryClient.setQueryData(['cold-chain', 'sessions', shipmentId], (prev) => {
        const list = Array.isArray(prev) ? prev.filter((s) => s.simulation_id !== session.simulation_id) : []
        return [session, ...list]
      })
      showSuccessBanner(autoPlay ? 'Automatic simulation session started' : 'Manual simulation session started')
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'sessions', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'readings', shipmentId] })
      queryClient.invalidateQueries({ queryKey: ['cold-chain', 'alerts', shipmentId] })
    },
    onError: (err, variables) => {
      if (!isCurrentOperation(variables)) return
      setActionError(getApiError(err, 'Failed to start simulation').message)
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
        queryClient.setQueryData(['cold-chain', 'sessions', shipmentId], (prev) => {
          const list = Array.isArray(prev) ? prev : []
          const exists = list.some((item) => item.simulation_id === session.simulation_id)
          if (exists) return list.map((item) => (item.simulation_id === session.simulation_id ? session : item))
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
      setActionError(getApiError(err, 'Simulation control failed').message)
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
        queryClient.setQueryData(['cold-chain', 'readings', shipmentId, sessionId || 'all', 1], (prev) => {
          const list = Array.isArray(prev) ? prev : []
          if (reading.reading_id && list.some((r) => r.reading_id === reading.reading_id)) return list
          return [reading, ...list].slice(0, 60)
        })
      }
      if (sessionId) {
        queryClient.setQueryData(['cold-chain', 'sessions', shipmentId], (prev) => {
          if (!Array.isArray(prev)) return prev
          return prev.map((item) =>
            item.simulation_id === sessionId
              ? {
                  ...item,
                  sequence: (validNumber(item.sequence) ?? 0) + 1,
                  simulated_elapsed_seconds:
                    (validNumber(item.simulated_elapsed_seconds) ?? 0) + (validNumber(item.interval_seconds) ?? 60),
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
      setActionError(getApiError(err, 'Failed to trigger single reading').message)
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
  const canSimulateSelected =
    capabilities?.manual_simulation_available !== false && isSimulateEligible(selectedShipment, hasSimulatePermission)
  const workerSupported = capabilities ? Boolean(capabilities.automatic_simulation_available) : false
  const workerUnavailable = Boolean(capabilities && !capabilities.automatic_simulation_available)
  const backendCapabilitiesError = capabilitiesQuery.isError

  const isMutating = [
    startSessionMutation,
    controlSessionMutation,
    nextReadingMutation,
    acknowledgeAlertMutation,
    resolveAlertMutation,
  ].some((m) => m.isPending && m.variables?.view === view)

  const anyTelemetryFetching = readingsQuery.isFetching || alertsQuery.isFetching || sessionsQuery.isFetching

  const produceInfo = selectedShipment?.produce_type || batchQuery.data?.produce_type || latestReading?.produce_type || null
  const routeInfo = bookingQuery.data
    ? `${bookingQuery.data.pickup_city}, ${bookingQuery.data.pickup_state} → ${bookingQuery.data.destination_city}, ${bookingQuery.data.destination_state}`
    : null

  const sessionStatusLabel = useMemo(() => {
    if (!activeSession) return latestStoppedSession ? 'No active session · Last session: Stopped' : 'No active session'
    if (activeSession.state === 'PAUSED') return 'Paused'
    if (activeSession.state === 'RUNNING') return activeSession.auto_play ? 'Running — Automatic' : 'Running — Manual'
    return activeSession.state
  }, [activeSession, latestStoppedSession])

  const workerStatusBadge = useMemo(() => {
    if (backendCapabilitiesError) return { label: 'Backend unavailable', tone: 'bg-rose-50 text-rose-800 border-rose-200' }
    if (!capabilities) return { label: 'Checking worker…', tone: 'bg-stone-100 text-stone-600 border-stone-200' }
    if (!capabilities.automatic_simulation_available) return { label: 'Worker unavailable', tone: 'bg-amber-50 text-amber-800 border-amber-200' }
    if (activeSession?.auto_error) return { label: 'Session error', tone: 'bg-rose-50 text-rose-800 border-rose-200' }
    if (activeSession?.state === 'PAUSED') return { label: 'Session paused', tone: 'bg-amber-50 text-amber-800 border-amber-200' }
    if (activeSession?.state === 'RUNNING' && activeSession.auto_play) {
      return { label: 'Worker processing normally', tone: 'bg-emerald-50 text-emerald-800 border-emerald-200' }
    }
    if (latestStoppedSession && !activeSession) return { label: 'Session stopped', tone: 'bg-stone-100 text-stone-700 border-stone-200' }
    return { label: 'Auto-play disabled', tone: 'bg-stone-100 text-stone-700 border-stone-200' }
  }, [backendCapabilitiesError, capabilities, activeSession, latestStoppedSession])

  const shipmentsLoading = activeShipmentsQuery.isLoading || historicalShipmentsQuery.isLoading
  const noShipmentsAtAll =
    !shipmentsLoading &&
    !activeShipmentsQuery.isError &&
    !historicalShipmentsQuery.isError &&
    activeOptions.length === 0 &&
    historicalOptions.length === 0
  const noEligibleShipments = !shipmentsLoading && !activeShipmentsQuery.isError && activeOptions.length === 0
  const driverUnlinked = userRole === ROLES.DRIVER && capabilities?.driver_profile_linked === false
  const hasValidChartPoints = chartData.some((pt) => pt.temperature !== null || pt.humidity !== null)

  return {
    can,
    userRole,
    requestedId,
    historyPage,
    setHistoryPage,
    draftScenario,
    setDraftScenario,
    draftPlaybackSpeed,
    setDraftPlaybackSpeed,
    actionError,
    setActionError,
    successMsg,
    activeAlertModal,
    setActiveAlertModal,
    correctiveAction,
    setCorrectiveAction,
    historySession,
    setHistorySession,
    alertStatus,
    setAlertStatus,
    alertPage,
    setAlertPage,
    readingPage,
    setReadingPage,
    activeShipmentsQuery,
    historicalShipmentsQuery,
    rawHistoricalList,
    matchedFromLists,
    requestedShipmentQuery,
    selectedShipment,
    selectedShipmentId,
    handleSelectShipment,
    activeOptions,
    historicalOptions,
    capabilities,
    sessionsQuery,
    parsedSessions,
    activeSession,
    latestStoppedSession,
    readingsQuery,
    parsedReadings,
    readings,
    alertsQuery,
    alerts,
    latestReading,
    chartData,
    tempMin,
    tempMax,
    humMin,
    humMax,
    displayedScenario,
    displayedPlaybackSpeed,
    speedOptions,
    triggerMutation,
    startSessionMutation,
    controlSessionMutation,
    nextReadingMutation,
    acknowledgeAlertMutation,
    resolveAlertMutation,
    handleRefreshAll,
    handleAlertActionSubmit,
    hasSimulatePermission,
    canSimulateSelected,
    workerSupported,
    workerUnavailable,
    isMutating,
    anyTelemetryFetching,
    produceInfo,
    routeInfo,
    sessionStatusLabel,
    workerStatusBadge,
    shipmentsLoading,
    noShipmentsAtAll,
    noEligibleShipments,
    driverUnlinked,
    hasValidChartPoints,
  }
}
