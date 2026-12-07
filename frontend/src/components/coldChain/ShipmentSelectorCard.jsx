import React from 'react'
import { Link } from 'react-router-dom'
import { MapPin, Package } from 'lucide-react'
import StatusBadge from '../common/StatusBadge'
import { getShipmentCanonicalId, getShipmentPublicLabel } from '../../hooks/useColdChainController'

export function ShipmentSelectorCard({
  selectedShipmentId,
  selectedShipment,
  handleSelectShipment,
  shipmentsLoading,
  activeOptions,
  historicalOptions,
  noShipmentsAtAll,
  historyPage,
  setHistoryPage,
  rawHistoricalList,
  historicalShipmentsQuery,
  canSimulateSelected,
  hasSimulatePermission,
  produceInfo,
  routeInfo,
}) {
  return (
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

          {(historyPage > 1 || rawHistoricalList.length === 20) && (
            <div className="flex items-center gap-1.5 text-xs font-mono shrink-0">
              <button
                type="button"
                disabled={historyPage <= 1 || historicalShipmentsQuery.isFetching}
                onClick={() => setHistoryPage((p) => Math.max(1, p - 1))}
                className="px-2 py-1 rounded border border-stone-200 glass-control disabled:opacity-40"
              >
                Prev
              </button>
              <span className="text-stone-500">Page {historyPage}</span>
              <button
                type="button"
                disabled={rawHistoricalList.length < 20 || historicalShipmentsQuery.isFetching}
                onClick={() => setHistoryPage((p) => p + 1)}
                className="px-2 py-1 rounded border border-stone-200 glass-control disabled:opacity-40"
              >
                Next
              </button>
            </div>
          )}
        </div>

        {selectedShipment && (
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 text-xs font-mono text-stone-600 min-w-0 max-w-full">
            <span className="font-bold text-stone-900 shrink-0">{getShipmentPublicLabel(selectedShipment)}</span>
            <StatusBadge status={selectedShipment.status} context="shipment" />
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
  )
}
