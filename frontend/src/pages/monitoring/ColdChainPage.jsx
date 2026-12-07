import React from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Clock, Radio, RefreshCw } from 'lucide-react'
import { getApiError } from '../../utils'
import PageHeader from '../../components/common/PageHeader'
import { getShipmentCanonicalId, useColdChainController } from '../../hooks/useColdChainController'
import { ShipmentSelectorCard } from '../../components/coldChain/ShipmentSelectorCard'
import { SimulationControlsPanel } from '../../components/coldChain/SimulationControlsPanel'
import { TelemetryMetricsGrid } from '../../components/coldChain/TelemetryMetricsGrid'
import { TelemetryChartPanel } from '../../components/coldChain/TelemetryChartPanel'
import { AlertResolveDialog, SensorAlertsPanel } from '../../components/coldChain/SensorAlertsPanel'

export default function ColdChainPage() {
  const c = useColdChainController()

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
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
            {c.latestReading?.simulated_delay && (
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
              onClick={c.handleRefreshAll}
              disabled={c.anyTelemetryFetching}
              className="inline-flex items-center gap-2 px-3.5 py-2 text-xs font-mono rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 shadow-xs transition-colors disabled:opacity-60"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${c.anyTelemetryFetching ? 'animate-spin' : ''}`} />
              <span>Refresh readings</span>
            </button>
          </div>
        }
      />

      {c.actionError && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 text-rose-600 shrink-0" />
            <span>{c.actionError}</span>
          </div>
          <button
            type="button"
            onClick={() => c.setActionError(null)}
            className="text-xs font-mono underline shrink-0"
          >
            Dismiss
          </button>
        </div>
      )}

      {c.successMsg && (
        <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-800 flex items-center gap-3">
          <CheckCircle2 className="h-5 w-5 text-emerald-600 shrink-0" />
          <span>{c.successMsg}</span>
        </div>
      )}

      {(c.activeShipmentsQuery.isError || c.historicalShipmentsQuery.isError) && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 text-rose-600 shrink-0" />
            <span>
              {getApiError(c.activeShipmentsQuery.error || c.historicalShipmentsQuery.error, 'Failed to fetch shipments').message}
            </span>
          </div>
          <button
            type="button"
            onClick={() => {
              c.activeShipmentsQuery.refetch()
              c.historicalShipmentsQuery.refetch()
            }}
            className="px-3 py-1 rounded-lg border border-rose-200 bg-white text-xs font-mono font-semibold text-rose-700 hover:bg-rose-100"
          >
            Retry shipments
          </button>
        </div>
      )}

      {c.requestedId && !c.matchedFromLists && c.requestedShipmentQuery.isError && (
        <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <AlertTriangle className="h-5 w-5 text-amber-600 shrink-0" />
            <span>
              Requested shipment ({c.requestedId}) could not be loaded:{' '}
              {getApiError(c.requestedShipmentQuery.error, 'Shipment unavailable or unauthorized').message}
            </span>
          </div>
          {(c.activeOptions[0] || c.historicalOptions[0]) && (
            <button
              type="button"
              onClick={() => c.handleSelectShipment(getShipmentCanonicalId(c.activeOptions[0] || c.historicalOptions[0]))}
              className="px-3 py-1 rounded-lg border border-amber-300 bg-white text-xs font-mono font-semibold text-amber-900 hover:bg-amber-100 shrink-0"
            >
              Select available shipment
            </button>
          )}
        </div>
      )}

      {c.driverUnlinked && (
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

      {c.noEligibleShipments && !c.driverUnlinked && (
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

      <ShipmentSelectorCard {...c} />
      <SimulationControlsPanel {...c} />
      <TelemetryMetricsGrid {...c} />
      <TelemetryChartPanel {...c} />
      <SensorAlertsPanel {...c} />

      <AlertResolveDialog
        activeAlertModal={c.activeAlertModal}
        onClose={() => c.setActiveAlertModal(null)}
        correctiveAction={c.correctiveAction}
        setCorrectiveAction={c.setCorrectiveAction}
        onSubmit={c.handleAlertActionSubmit}
        isPending={c.resolveAlertMutation.isPending}
      />
    </div>
  )
}
