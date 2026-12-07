import React from 'react'
import { MapPin, Plus } from 'lucide-react'

export function ShipmentTimelineSection({
  stages,
  activeIdx,
  shipmentStatus,
  checkpointsError,
  checkpointsLoading,
  checkpoints,
  retryCheckpoints,
  canRecordCheckpoint,
  onOpenCheckpointModal,
}) {
  return (
    <div className="lg:col-span-2 space-y-6">
      <div className="glass-panel border border-stone-200 rounded-2xl p-6 sm:p-8 shadow-sm">
        <div className="mb-6 flex justify-between items-center pb-4 border-b border-stone-100">
          <h2 className="text-base font-bold text-stone-900 flex items-center gap-2">
            <span className="w-2 h-2 rounded-full bg-[#244634]" />
            Connected Consignment Timeline
          </h2>
          <span className="text-xs font-mono text-stone-500 font-medium">
            Stage {activeIdx + 1} of {stages.length}
          </span>
        </div>

        <div className="relative pl-6 space-y-8 before:absolute before:left-3 before:top-2 before:bottom-2 before:w-0.5 before:bg-stone-200">
          {stages.map((stage, idx) => {
            const isPast = idx < activeIdx
            const isCurrent = idx === activeIdx

            return (
              <div key={stage.key} className="relative flex items-start gap-4">
                <div
                  className={`absolute -left-6 top-1 w-6 h-6 rounded-full flex items-center justify-center text-xs transition-all ${
                    isPast
                      ? 'bg-[#244634] text-white font-bold ring-4 ring-[#244634]/10'
                      : isCurrent
                      ? 'bg-amber-500 text-white font-bold ring-4 ring-amber-500/20 shadow-xs'
                      : 'bg-white border-2 border-stone-300 text-stone-400 font-mono'
                  }`}
                >
                  {isPast ? '✓' : idx + 1}
                </div>

                <div className="pl-4">
                  <div className="flex items-center gap-2.5">
                    <h3
                      className={`text-sm font-mono font-bold ${
                        isCurrent ? 'text-amber-800' : isPast ? 'text-stone-900' : 'text-stone-400'
                      }`}
                    >
                      {stage.label}
                    </h3>
                    {isCurrent && (
                      <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-amber-100 text-amber-900 font-semibold border border-amber-200 animate-pulse">
                        {['CANCELLED', 'DELIVERY_REJECTED', 'PARTIALLY_DELIVERED', 'DELIVERED'].includes(shipmentStatus)
                          ? 'Final outcome'
                          : 'Active stage'}
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-stone-500 mt-0.5 font-sans leading-relaxed">{stage.desc}</p>
                </div>
              </div>
            )
          })}
        </div>
      </div>

      <div className="glass-panel border border-stone-200 rounded-2xl p-6 sm:p-8 shadow-sm space-y-5">
        <div className="flex items-center justify-between pb-4 border-b border-stone-100">
          <div className="flex items-center gap-2">
            <MapPin className="w-5 h-5 text-[#244634]" />
            <h3 className="text-base font-bold text-stone-900">Corridor Milestones & Checkpoints</h3>
          </div>

          {canRecordCheckpoint && (
            <button
              type="button"
              onClick={onOpenCheckpointModal}
              className="px-3 py-1.5 rounded-lg bg-stone-100 border border-stone-200 hover:bg-stone-200/80 text-stone-700 text-xs font-mono font-semibold flex items-center gap-1.5 transition-all"
            >
              <Plus className="w-3.5 h-3.5" /> Log Checkpoint
            </button>
          )}
        </div>

        {checkpointsError ? (
          <p role="alert" className="text-xs font-mono text-red-700">
            Unable to load checkpoints.{' '}
            <button type="button" onClick={() => retryCheckpoints()} className="underline ml-1">
              Retry
            </button>
          </p>
        ) : checkpointsLoading ? (
          <div className="py-6 text-center text-xs font-mono text-stone-400 animate-pulse">
            Querying corridor milestones...
          </div>
        ) : checkpoints.length === 0 ? (
          <div className="py-8 text-center text-xs font-mono text-stone-500">
            No checkpoints logged along this corridor yet. Drivers and operators log checkpoints at tollways and transit hubs.
          </div>
        ) : (
          <div className="divide-y divide-stone-100 font-mono text-xs">
            {checkpoints.map((cp) => (
              <div key={cp.id || cp._id} className="py-3 flex items-center justify-between">
                <div>
                  <div className="flex items-center gap-2 font-sans">
                    <span className="text-xs font-bold text-stone-900 font-mono">{cp.name}</span>
                    <span className="text-[11px] text-stone-500 font-sans">({cp.city})</span>
                  </div>
                  <p className="text-[11px] text-stone-500 mt-0.5 font-sans">
                    {cp.recorded_at ? new Date(cp.recorded_at).toLocaleString() : ''}
                  </p>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
