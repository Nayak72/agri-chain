import { useState, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router-dom'
import { deliveryApi } from '../../api/monitoring.api'
import { shipmentsApi } from '../../api/commerce.api'
import { useAuth } from '../../context/AuthContext'
import { ROLES, normalizeRole } from '../../constants/roles'
import { formatWeight, getApiError } from '../../utils'
import PageHeader from '../../components/common/PageHeader'
import StatusBadge from '../../components/common/StatusBadge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'

export default function DeliveriesListPage() {
  const client = useQueryClient()
  const { user } = useAuth()
  const buyer = normalizeRole(user?.role) === ROLES.BUYER
  const location = useLocation()
  const [selected, setSelected] = useState(location.state?.shipmentId || '')
  const [form, setForm] = useState({
    delivered_quantity_kg: '',
    damaged_quantity_kg: '0',
    missing_quantity_kg: '0',
    received_by: user?.full_name || '',
  })
  const [alertsReviewed, setAlertsReviewed] = useState(false)
  const [reason, setReason] = useState('')
  const [confirmRejectOpen, setConfirmRejectOpen] = useState(false)
  const [error, setError] = useState('')

  const { data: reportData = [], isLoading: loadingReports, isError: reportError, refetch: retryReports } = useQuery({
    queryKey: ['delivery-reports'],
    queryFn: () => deliveryApi.reports().then(r => r.data),
  })
  const { data: shipments = [], isLoading: loadingShipments, isError: shipmentError, refetch: retryShipments } = useQuery({
    queryKey: ['shipments-for-delivery'],
    queryFn: () => shipmentsApi.list({ status: 'OUT_FOR_DELIVERY' }).then(r => r.data),
    enabled: buyer,
  })
  const reports = Array.isArray(reportData) ? reportData : reportData.items || []
  const eligible = shipments.filter(s => s.status === 'OUT_FOR_DELIVERY')
  const shipment = eligible.find(s => s.id === selected || s.shipment_id === selected)

  useEffect(() => {
    setForm({
      delivered_quantity_kg: String(shipment?.loaded_weight_kg ?? ''),
      damaged_quantity_kg: '0',
      missing_quantity_kg: '0',
      received_by: user?.full_name || '',
    })
    setAlertsReviewed(false)
    setReason('')
    setConfirmRejectOpen(false)
    setError('')
  }, [shipment?.id, shipment?.loaded_weight_kg, user?.full_name])

  const quantitiesValid = ['delivered_quantity_kg', 'damaged_quantity_kg', 'missing_quantity_kg']
    .every(key => /^\d+(?:\.\d{1,3})?$/.test(form[key]) && Number.isFinite(Number(form[key])))
  const sum = Number(form.delivered_quantity_kg) + Number(form.damaged_quantity_kg) + Number(form.missing_quantity_kg)
  const valid =
    shipment &&
    (!shipment.active_alert_count || alertsReviewed) &&
    quantitiesValid &&
    Math.abs(sum - Number(shipment.loaded_weight_kg)) < 0.000001 &&
    form.received_by.trim()

  const refresh = () => {
    client.invalidateQueries()
    setConfirmRejectOpen(false)
    setError('')
    setSelected('')
  }

  const confirm = useMutation({
    mutationFn: () => deliveryApi.confirmDelivery(selected, {
      ...form,
      alerts_reviewed: alertsReviewed,
      delivered_quantity_kg: Number(form.delivered_quantity_kg),
      damaged_quantity_kg: Number(form.damaged_quantity_kg),
      missing_quantity_kg: Number(form.missing_quantity_kg),
    }),
    onSuccess: refresh,
    onError: e => setError(getApiError(e, 'Delivery confirmation failed').message),
  })

  const reject = useMutation({
    mutationFn: () => deliveryApi.rejectDelivery(selected, { reason, received_by: form.received_by }),
    onSuccess: refresh,
    onError: e => {
      setConfirmRejectOpen(false)
      setError(getApiError(e, 'Delivery rejection failed').message)
    },
  })

  return (
    <div className="space-y-6 p-4 sm:p-6">
      <PageHeader eyebrow="Proof of Delivery" title="Deliveries" description="Buyer proof of delivery and inspection reports" />

      {loadingShipments && <p className="text-xs font-mono text-stone-500">Loading shipments…</p>}
      {shipmentError && (
        <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">
          Unable to load shipments.{' '}
          <button type="button" onClick={() => retryShipments()} className="underline font-semibold ml-1 cursor-pointer">Retry</button>
        </p>
      )}

      {buyer && !loadingShipments && !shipmentError && (
        <section className="rounded-xl border glass-panel p-5 space-y-5">
          <div className="space-y-2">
            <h2 className="text-base font-semibold text-stone-900">Record delivery</h2>
            <label htmlFor="delivery-shipment-select" className="block text-xs font-mono uppercase text-stone-600">
              Select Out-for-Delivery Shipment
            </label>
            <select
              id="delivery-shipment-select"
              className="w-full max-w-md border glass-control rounded-xl p-2.5 text-sm"
              value={shipment?.id || ''}
              onChange={e => setSelected(e.target.value)}
            >
              <option value="">Choose shipment</option>
              {eligible.map(s => (
                <option value={s.id} key={s.id}>{s.shipment_id}</option>
              ))}
            </select>
          </div>

          {shipment && (
            <div className="space-y-5">
              {shipment.active_alert_count > 0 && (
                <div className="p-3.5 rounded-xl border border-amber-200 bg-amber-50/70 space-y-2 text-xs">
                  <Link to={`/cold-chain?shipmentId=${shipment.id}`} className="font-semibold text-amber-900 underline">
                    Review cold-chain alerts
                  </Link>
                  <label className="flex items-start gap-2 text-amber-900">
                    <input
                      type="checkbox"
                      checked={alertsReviewed}
                      onChange={e => setAlertsReviewed(e.target.checked)}
                    />
                    <span>I reviewed the {shipment.active_alert_count} unresolved cold-chain alerts and inspected the cargo.</span>
                  </label>
                </div>
              )}

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
                {/* Confirm / Partial Delivery Form */}
                <div className="p-4 rounded-xl border border-stone-200 glass-inset space-y-3">
                  <h3 className="text-sm font-semibold text-stone-900">Confirm or Partial Delivery</h3>
                  <p className="text-xs font-mono text-stone-600">Loaded weight: {formatWeight(shipment.loaded_weight_kg)}</p>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    {[
                      ['delivered_quantity_kg', 'Delivered kg'],
                      ['damaged_quantity_kg', 'Damaged kg'],
                      ['missing_quantity_kg', 'Missing kg'],
                    ].map(([key, label]) => (
                      <div key={key} className="space-y-1">
                        <label htmlFor={`delivery-${key}`} className="block text-xs font-mono text-stone-700">
                          {label}
                        </label>
                        <input
                          id={`delivery-${key}`}
                          className="w-full border glass-control rounded-xl p-2 text-sm font-mono"
                          type="number"
                          min="0"
                          step="0.001"
                          value={form[key]}
                          onChange={e => setForm(prev => ({ ...prev, [key]: e.target.value }))}
                        />
                      </div>
                    ))}
                  </div>
                  <p className={`text-xs font-mono ${valid ? 'text-green-700' : 'text-red-700'}`}>
                    Total {formatWeight(sum)} / {formatWeight(shipment.loaded_weight_kg)}
                  </p>
                  <div className="space-y-1">
                    <label htmlFor="delivery-received-by" className="block text-xs font-mono text-stone-700">
                      Received by
                    </label>
                    <input
                      id="delivery-received-by"
                      className="w-full border glass-control rounded-xl p-2 text-sm"
                      value={form.received_by}
                      onChange={e => setForm(prev => ({ ...prev, received_by: e.target.value }))}
                    />
                  </div>
                  <button
                    type="button"
                    className="glass-button rounded-xl bg-forest px-4 py-2.5 min-h-[42px] text-white font-medium disabled:opacity-50 cursor-pointer"
                    disabled={!valid || confirm.isPending}
                    onClick={() => confirm.mutate()}
                  >
                    {confirm.isPending ? 'Submitting...' : 'Confirm delivery'}
                  </button>
                </div>

                {/* Reject Full Delivery Form */}
                <div className="p-4 rounded-xl border border-rose-200 bg-rose-50/40 space-y-3">
                  <h3 className="text-sm font-semibold text-rose-900">Full Delivery Rejection</h3>
                  <p className="text-xs text-rose-800">
                    Rejects all {formatWeight(shipment.loaded_weight_kg)} for return inspection to the origin warehouse.
                  </p>
                  <div className="space-y-1">
                    <label htmlFor="delivery-rejection-reason" className="block text-xs font-mono text-rose-900">
                      Rejection reason
                    </label>
                    <input
                      id="delivery-rejection-reason"
                      className="w-full border border-rose-200 glass-control rounded-xl p-2 text-sm"
                      value={reason}
                      onChange={e => setReason(e.target.value)}
                    />
                  </div>
                  <button
                    type="button"
                    className="rounded-xl bg-red-700 hover:bg-red-800 px-4 py-2.5 min-h-[42px] text-white font-medium disabled:opacity-50 cursor-pointer"
                    disabled={!reason.trim() || !form.received_by.trim() || reject.isPending}
                    onClick={() => setConfirmRejectOpen(true)}
                  >
                    Reject delivery
                  </button>
                </div>
              </div>
            </div>
          )}
        </section>
      )}

      {error && <p role="alert" className="text-red-700 text-sm">{error}</p>}

      <Dialog open={confirmRejectOpen} onOpenChange={setConfirmRejectOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirm Delivery Rejection</DialogTitle>
            <DialogDescription>
              Reject the entire consignment ({formatWeight(shipment?.loaded_weight_kg)}) for {shipment?.shipment_id}? Reason: {reason}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <button
              type="button"
              onClick={() => setConfirmRejectOpen(false)}
              className="px-4 py-2 rounded-lg border border-stone-200 text-sm text-stone-700 hover:bg-stone-50 cursor-pointer"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={reject.isPending}
              onClick={() => reject.mutate()}
              className="px-4 py-2 rounded-lg bg-red-700 text-white text-sm font-medium hover:bg-red-800 disabled:opacity-50 cursor-pointer"
            >
              {reject.isPending ? 'Rejecting...' : 'Confirm rejection'}
            </button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <section className="rounded-xl border glass-panel p-5">
        <h2 className="font-semibold mb-3 text-stone-900">Reports</h2>
        {loadingReports && <p className="text-xs font-mono text-stone-500">Loading reports…</p>}
        {reportError && (
          <p role="alert" className="text-sm text-rose-700">
            Unable to load reports.{' '}
            <button type="button" onClick={() => retryReports()} className="underline font-semibold ml-1 cursor-pointer">Retry</button>
          </p>
        )}
        {!reportError && !loadingReports && reports.length === 0 && <p className="text-sm text-stone-500">No delivery reports yet.</p>}
        {reports.map(r => (
          <div key={r.id} className="border-t py-3 flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
            <div className="flex items-center gap-2">
              <Link className="text-green-800 underline font-semibold" to={`/deliveries/${r.id}`}>{r.report_id}</Link>
              {r.shipment_public_id && <span className="text-stone-500">({r.shipment_public_id})</span>}
            </div>
            <div className="flex items-center gap-3">
              <span>{formatWeight(r.delivered_quantity_kg)} delivered</span>
              <StatusBadge status={r.status} />
            </div>
          </div>
        ))}
      </section>
    </div>
  )
}
