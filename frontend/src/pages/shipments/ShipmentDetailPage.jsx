import { useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Thermometer, AlertTriangle } from 'lucide-react'
import { shipmentsApi, checkpointsApi, freightBookingsApi } from '../../api/commerce.api'
import { useAuth } from '../../context/AuthContext'
import { ROLES, normalizeRole } from '../../constants/roles'
import { formatStatus, getApiError } from '../../utils'
import PageHeader from '../../components/common/PageHeader'
import StatusBadge from '../../components/common/StatusBadge'
import { ShipmentLoadDialog, ShipmentCheckpointDialog, ShipmentCancelDialog } from '../../components/shipments/ShipmentActionModals'
import { ShipmentReturnReconciliationPanel } from '../../components/shipments/ShipmentReturnReconciliationPanel'
import { ShipmentTimelineSection } from '../../components/shipments/ShipmentTimelineSection'
import { ShipmentAssetsSidebar } from '../../components/shipments/ShipmentAssetsSidebar'

const TIMELINE_STAGES = [
  { key: 'DRIVER_ASSIGNED', label: 'Driver & Fleet Bound', desc: 'Commercial fleet asset and driver assigned' },
  { key: 'LOADED', label: 'Cargo Loaded', desc: 'Scale weight verified and manifests signed' },
  { key: 'DISPATCHED', label: 'Dispatched', desc: 'Outbound departure logged on cryptographic audit ledger' },
  { key: 'IN_TRANSIT', label: 'In Transit', desc: 'Active cold-chain telemetry and corridor checkpoint tracking active' },
  { key: 'ARRIVED_AT_DESTINATION', label: 'Arrived at Destination', desc: 'Consignment arrived at destination facility' },
  { key: 'OUT_FOR_DELIVERY', label: 'Out for Delivery', desc: 'Local delivery transit and buyer proof of delivery' },
  { key: 'DELIVERED', label: 'Delivered', desc: 'Buyer proof of delivery recorded' },
]

export default function ShipmentDetailPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const userRole = normalizeRole(user?.role)

  const [actionError, setActionError] = useState('')
  const [showLoadModal, setShowLoadModal] = useState(false)
  const [showCancelModal, setShowCancelModal] = useState(false)
  const [cancelReason, setCancelReason] = useState('')
  const [actualWeight, setActualWeight] = useState('')
  const [actualPackageCount, setActualPackageCount] = useState('100')
  const [returnCondition, setReturnCondition] = useState('')
  const [returnInspected, setReturnInspected] = useState(false)
  const [requestedReturnMode, setReturnMode] = useState('full')
  const [partialUsable, setPartialUsable] = useState('')
  const [recovered, setRecovered] = useState('')
  const [recoveryReason, setRecoveryReason] = useState('')
  const [partialMissing, setPartialMissing] = useState('')
  const [partialDamaged, setPartialDamaged] = useState('0')
  const [partialRejected, setPartialRejected] = useState('0')
  const [partialDisposition, setPartialDisposition] = useState('')
  const [returnReceivedBy, setReturnReceivedBy] = useState(user?.full_name || '')
  const [showCheckpointModal, setShowCheckpointModal] = useState(false)
  const [checkpointForm, setCheckpointForm] = useState({ name: '', city: '' })

  const { data: shipment, isLoading, error } = useQuery({
    queryKey: ['shipment', id],
    queryFn: () => shipmentsApi.get(id).then((res) => res.data),
  })

  const sId = shipment?.id || shipment?._id || id
  const { data: booking, isError: bookingError } = useQuery({
    queryKey: ['shipment-booking', shipment?.booking_id],
    queryFn: () => freightBookingsApi.get(shipment.booking_id).then((r) => r.data),
    enabled: !!shipment?.booking_id && [ROLES.ADMIN, ROLES.TRANSPORTER, ROLES.BUYER, ROLES.FARMER].includes(userRole),
  })

  const { data: checkpointsData, isLoading: checkpointsLoading, isError: checkpointsError, refetch: retryCheckpoints } = useQuery({
    queryKey: ['shipment-checkpoints', sId],
    queryFn: () => checkpointsApi.list({ shipment_id: sId }).then((res) => res.data),
    enabled: !!sId,
  })
  const checkpoints = Array.isArray(checkpointsData) ? checkpointsData : checkpointsData?.items || []

  const makeActionMutation = (mutationFn, fallbackMsg) =>
    useMutation({
      mutationFn,
      onSuccess: () => {
        queryClient.invalidateQueries()
        setActionError('')
      },
      onError: (err) => setActionError(getApiError(err, fallbackMsg).message),
    })

  const dispatchMutation = makeActionMutation(() => shipmentsApi.dispatch(id), 'Dispatch failed.')
  const startTransitMutation = makeActionMutation(() => shipmentsApi.startTransit(id), 'Failed to start transit.')
  const arriveMutation = makeActionMutation(() => shipmentsApi.arrive(id), 'Failed to record arrival.')
  const outForDeliveryMutation = makeActionMutation(() => shipmentsApi.outForDelivery(id), 'Failed to transition to out for delivery.')

  const cancelMutation = useMutation({
    mutationFn: (reason) => shipmentsApi.cancel(id, reason),
    onSuccess: () => {
      queryClient.invalidateQueries()
      setShowCancelModal(false)
      setCancelReason('')
      setActionError('')
    },
    onError: (err) => {
      setShowCancelModal(false)
      setActionError(getApiError(err, 'Failed to cancel shipment.').message)
    },
  })

  const returnMutation = makeActionMutation(
    () =>
      shipmentsApi.receiveReturn(id, {
        returned_quantity_kg: shipment.loaded_weight_kg,
        condition: returnCondition.trim(),
        inspected_usable: returnInspected,
      }),
    'Failed to record return.'
  )

  const partialReturnMutation = makeActionMutation(
    () =>
      shipmentsApi.receivePartialReturn(id, {
        usable_quantity_kg: parseFloat(partialUsable) || 0,
        damaged_quantity_kg: parseFloat(partialDamaged) || 0,
        rejected_quantity_kg: parseFloat(partialRejected) || 0,
        recovered_quantity_kg: Number(recovered),
        recovery_reason: recoveryReason.trim() || null,
        missing_quantity_kg: partialMissing === '' ? null : Number(partialMissing),
        condition: returnCondition.trim(),
        disposition_notes: partialDisposition.trim() || undefined,
        received_by: returnReceivedBy.trim() || user?.full_name || 'Warehouse Operator',
        inspected_usable: returnInspected,
      }),
    'Failed to record partial return.'
  )

  const loadMutation = useMutation({
    mutationFn: (data) => shipmentsApi.load(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries()
      setShowLoadModal(false)
      setActionError('')
    },
    onError: (err) => setActionError(getApiError(err, 'Loading failed.').message),
  })

  const createCheckpointMutation = useMutation({
    mutationFn: (data) => checkpointsApi.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['shipment-checkpoints', sId] })
      setShowCheckpointModal(false)
      setCheckpointForm({ name: '', city: '' })
      setActionError('')
    },
    onError: (err) => setActionError(getApiError(err, 'Checkpoint creation failed.').message),
  })

  const handleLoadSubmit = (e) => {
    e.preventDefault()
    loadMutation.mutate({
      actual_weight_kg: parseFloat(actualWeight),
      actual_package_count: parseInt(actualPackageCount, 10),
      batch_quantities: [],
    })
  }

  const handleCheckpointSubmit = (e) => {
    e.preventDefault()
    if (!checkpointForm.name.trim() || !checkpointForm.city.trim()) {
      setActionError('Please provide milestone name and city.')
      return
    }
    createCheckpointMutation.mutate({
      shipment_id: sId,
      name: checkpointForm.name.trim(),
      city: checkpointForm.city.trim(),
    })
  }

  if (isLoading) {
    return (
      <div className="min-h-[60vh] flex flex-col items-center justify-center space-y-3">
        <div className="w-8 h-8 border-3 border-stone-200 border-t-[#244634] rounded-full animate-spin" />
        <span className="text-stone-500 font-mono text-xs tracking-wide">Reading consignment timeline...</span>
      </div>
    )
  }

  if (error || !shipment) {
    return (
      <div className="max-w-xl mx-auto py-16 text-center">
        <div className="p-8 rounded-2xl glass-panel border border-stone-200 shadow-sm">
          <AlertTriangle className="w-12 h-12 text-amber-500 mx-auto mb-3" />
          <h2 className="text-xl font-bold text-stone-900 mb-1">Shipment Not Found</h2>
          <p className="text-stone-500 text-sm mb-6">Could not retrieve shipment record for ID: {id}</p>
          <button
            type="button"
            onClick={() => navigate('/shipments')}
            className="px-5 py-2.5 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white text-sm font-semibold transition-all"
          >
            Return to Shipments List
          </button>
        </div>
      </div>
    )
  }

  const history = shipment.status_history || []
  let stages = TIMELINE_STAGES
  if (shipment.status === 'CANCELLED') {
    stages = stages.filter((stage) => history.some((entry) => entry.status === stage.key))
  } else if (['DELIVERY_REJECTED', 'PARTIALLY_DELIVERED'].includes(shipment.status)) {
    stages = stages.slice(0, -1)
  }
  if (stages !== TIMELINE_STAGES) {
    stages = [
      ...stages,
      { key: shipment.status, label: formatStatus(shipment.status), desc: shipment.cancellation_reason || 'Buyer inspection recorded' },
    ]
  }
  const activeIdx = stages.findIndex((stage) => stage.key === shipment.status)
  const returnMode = shipment.status === 'CANCELLED' ? requestedReturnMode : 'partial'
  const routeDesc = booking
    ? `Corridor Route: ${booking.pickup_city} (${booking.pickup_state}) → ${booking.destination_city} (${booking.destination_state})`
    : bookingError
    ? 'Unable to load route'
    : undefined

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
      <PageHeader
        breadcrumbs={[{ label: 'Shipments', href: '/shipments' }, { label: shipment.shipment_id || sId }]}
        title={shipment.shipment_id || sId}
        description={routeDesc}
        badge={
          <>
            <StatusBadge status={shipment.status} context="shipment" />
            {shipment.is_delayed && <span className="ml-2 rounded bg-amber-100 px-2 py-1 text-amber-800">Delayed</span>}
          </>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => navigate('/cold-chain', { state: { shipmentId: sId } })}
              className="inline-flex items-center gap-2 px-3.5 py-2 text-xs font-mono font-semibold rounded-lg border border-cyan-200 bg-cyan-50 text-cyan-800 hover:bg-cyan-100 shadow-xs transition-all"
            >
              <Thermometer className="w-4 h-4 text-cyan-700" />
              <span>Cold-Chain Telemetry</span>
            </button>

            {shipment.allowed_actions?.load && (
              <button
                type="button"
                onClick={() => {
                  setActualWeight(String(shipment.cargo_quantity_kg || 2000))
                  setActualPackageCount(String(shipment.package_count || 100))
                  setShowLoadModal(true)
                }}
                className="px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-xs font-mono font-bold shadow-xs transition-all"
              >
                Log Cargo Loading
              </button>
            )}

            {shipment.allowed_actions?.dispatch && (
              <button
                type="button"
                onClick={() => dispatchMutation.mutate()}
                disabled={dispatchMutation.isPending}
                className="px-4 py-2 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white text-xs font-mono font-bold shadow-xs transition-all disabled:opacity-50"
              >
                {dispatchMutation.isPending ? 'Dispatching...' : 'Dispatch Consignment'}
              </button>
            )}

            {shipment.allowed_actions?.start_transit && (
              <button
                type="button"
                onClick={() => startTransitMutation.mutate()}
                disabled={startTransitMutation.isPending}
                className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-mono font-bold shadow-xs transition-all disabled:opacity-50"
              >
                {startTransitMutation.isPending ? 'Starting Transit...' : 'Start Transit'}
              </button>
            )}

            {shipment.allowed_actions?.arrive && (
              <button
                type="button"
                onClick={() => arriveMutation.mutate()}
                disabled={arriveMutation.isPending}
                className="px-4 py-2 rounded-lg bg-teal-600 hover:bg-teal-700 text-white text-xs font-mono font-bold shadow-xs transition-all disabled:opacity-50"
              >
                {arriveMutation.isPending ? 'Recording Arrival...' : 'Mark Arrived at Destination'}
              </button>
            )}

            {shipment.allowed_actions?.out_for_delivery && (
              <button
                type="button"
                onClick={() => outForDeliveryMutation.mutate()}
                disabled={outForDeliveryMutation.isPending}
                className="px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-xs font-mono font-bold shadow-xs transition-all disabled:opacity-50"
              >
                {outForDeliveryMutation.isPending ? 'Updating...' : 'Set Out for Delivery'}
              </button>
            )}

            {shipment.allowed_actions?.confirm_delivery && (
              <button
                type="button"
                onClick={() => navigate('/deliveries', { state: { shipmentId: sId } })}
                className="px-4 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-xs font-mono font-bold shadow-xs transition-all"
              >
                Record Delivery Inspection
              </button>
            )}

            {shipment.status === 'OUT_FOR_DELIVERY' && !shipment.allowed_actions?.confirm_delivery && (
              <span className="text-xs font-mono text-stone-600">Awaiting delivery inspection by the buyer.</span>
            )}

            {shipment.allowed_actions?.cancel && (
              <button
                type="button"
                onClick={() => setShowCancelModal(true)}
                disabled={cancelMutation.isPending}
                className="px-3.5 py-2 rounded-lg border border-rose-200 bg-rose-50 hover:bg-rose-100 text-rose-700 text-xs font-mono font-semibold transition-all disabled:opacity-50"
              >
                {cancelMutation.isPending ? 'Cancelling...' : 'Cancel'}
              </button>
            )}
          </div>
        }
      />

      {actionError && (
        <div role="alert" className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-xs font-mono flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0" />
          <span>{actionError}</span>
        </div>
      )}

      <ShipmentReturnReconciliationPanel
        shipment={shipment}
        returnMode={returnMode}
        setReturnMode={setReturnMode}
        returnCondition={returnCondition}
        setReturnCondition={setReturnCondition}
        returnInspected={returnInspected}
        setReturnInspected={setReturnInspected}
        partialUsable={partialUsable}
        setPartialUsable={setPartialUsable}
        partialDamaged={partialDamaged}
        setPartialDamaged={setPartialDamaged}
        partialRejected={partialRejected}
        setPartialRejected={setPartialRejected}
        recovered={recovered}
        setRecovered={setRecovered}
        recoveryReason={recoveryReason}
        setRecoveryReason={setRecoveryReason}
        partialMissing={partialMissing}
        setPartialMissing={setPartialMissing}
        partialDisposition={partialDisposition}
        setPartialDisposition={setPartialDisposition}
        returnReceivedBy={returnReceivedBy}
        setReturnReceivedBy={setReturnReceivedBy}
        returnMutation={returnMutation}
        partialReturnMutation={partialReturnMutation}
        setActionError={setActionError}
      />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <ShipmentTimelineSection
          stages={stages}
          activeIdx={activeIdx}
          shipmentStatus={shipment.status}
          checkpointsError={checkpointsError}
          checkpointsLoading={checkpointsLoading}
          checkpoints={checkpoints}
          retryCheckpoints={retryCheckpoints}
          canRecordCheckpoint={Boolean(shipment.allowed_actions?.record_checkpoint)}
          onOpenCheckpointModal={() => setShowCheckpointModal(true)}
        />

        <ShipmentAssetsSidebar
          shipment={shipment}
          shipmentKey={sId}
          onOpenColdChain={(sid) => navigate('/cold-chain', { state: { shipmentId: sid } })}
        />
      </div>

      <ShipmentLoadDialog
        open={showLoadModal}
        onOpenChange={setShowLoadModal}
        actualWeight={actualWeight}
        setActualWeight={setActualWeight}
        actualPackageCount={actualPackageCount}
        setActualPackageCount={setActualPackageCount}
        onSubmit={handleLoadSubmit}
        isPending={loadMutation.isPending}
      />

      <ShipmentCheckpointDialog
        open={showCheckpointModal}
        onOpenChange={setShowCheckpointModal}
        checkpointForm={checkpointForm}
        setCheckpointForm={setCheckpointForm}
        onSubmit={handleCheckpointSubmit}
        isPending={createCheckpointMutation.isPending}
      />

      <ShipmentCancelDialog
        open={showCancelModal}
        onOpenChange={setShowCancelModal}
        reason={cancelReason}
        setReason={setCancelReason}
        onConfirm={(reason) => cancelMutation.mutate(reason)}
        isPending={cancelMutation.isPending}
      />
    </div>
  )
}
