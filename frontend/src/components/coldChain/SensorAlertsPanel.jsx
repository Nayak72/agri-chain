import React from 'react'
import { AlertTriangle } from 'lucide-react'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog'
import { formatDate, getApiError } from '../../utils'
import { formatMetricNumber, formatThresholdRange } from '../../utils/telemetry'

export function SensorAlertsPanel({
  alerts,
  alertsQuery,
  alertStatus,
  setAlertStatus,
  alertPage,
  setAlertPage,
  can,
  isMutating,
  triggerMutation,
  acknowledgeAlertMutation,
  selectedShipmentId,
  setActiveAlertModal,
  setCorrectiveAction,
}) {
  return (
    <section aria-label="Sensor excursion alerts" className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
      <div className="flex items-center justify-between mb-4 pb-3 border-b border-stone-100">
        <div className="flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 text-amber-600" />
          <h2 className="text-base font-semibold text-stone-900">SLA Breach &amp; Sensor Excursion Log</h2>
        </div>
        <span className="text-xs font-mono text-stone-500 font-medium">{alerts.length} incidents recorded</span>
      </div>

      <div className="flex flex-wrap items-center gap-3 mb-4 text-xs font-mono">
        <label className="flex items-center gap-2 text-stone-700 font-semibold">
          Alert history
          <select
            value={alertStatus}
            onChange={(e) => {
              setAlertStatus(e.target.value)
              setAlertPage(1)
            }}
            className="glass-control border border-stone-200 rounded-lg px-2.5 py-1.5 font-normal text-stone-900"
          >
            <option value="ACTIVE">Active</option>
            <option value="RESOLVED">Resolved</option>
          </select>
        </label>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={alertPage === 1}
            onClick={() => setAlertPage((p) => p - 1)}
            className="px-2.5 py-1 rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 disabled:opacity-40"
          >
            Previous alerts
          </button>
          <button
            type="button"
            disabled={alerts.length < 20}
            onClick={() => setAlertPage((p) => p + 1)}
            className="px-2.5 py-1 rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 disabled:opacity-40"
          >
            Older alerts
          </button>
        </div>
      </div>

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
                    <td className="py-3 px-3 text-stone-500 whitespace-nowrap">{formatDate(alert.created_at)}</td>
                    <td className="py-3 px-3 font-semibold text-stone-900">{alert.alert_type}</td>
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
                      <div className="font-mono text-stone-900 font-semibold">Observed: {observedText}</div>
                      <div className="text-[11px] text-stone-500 font-mono">Safe range: {safeRangeText}</div>
                      {alert.message && <div className="text-[11px] text-stone-600 mt-0.5">{alert.message}</div>}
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
                      {alert.status === 'RESOLVED' && <span className="text-stone-400 text-[11px] font-sans">Resolved</span>}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

export function AlertResolveDialog({
  activeAlertModal,
  onClose,
  correctiveAction,
  setCorrectiveAction,
  onSubmit,
  isPending,
}) {
  return (
    <Dialog open={!!activeAlertModal} onOpenChange={(value) => { if (!value) onClose() }}>
      <DialogContent showCloseButton={false} aria-label="Resolve Sensor Excursion" className="w-full max-w-md rounded-2xl border border-stone-200 glass-dialog p-6 shadow-xl">
        <DialogHeader className="mb-4">
          <DialogTitle className="text-lg font-bold text-stone-900">Resolve Sensor Excursion</DialogTitle>
          <DialogDescription className="text-xs text-stone-500 font-sans">
            {activeAlertModal?.alert.message || 'SLA threshold breach detected.'}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={onSubmit} className="space-y-4">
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
              onClick={onClose}
              className="px-4 py-2 rounded-lg border border-stone-200 glass-control hover:bg-stone-50 text-stone-700 text-xs font-mono uppercase transition-colors"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isPending}
              className="px-4 py-2 rounded-lg bg-[#244634] hover:bg-[#1b3527] disabled:opacity-50 text-white text-xs font-mono font-semibold uppercase tracking-wider transition-all"
            >
              {isPending ? 'Submitting...' : 'Confirm Action'}
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
