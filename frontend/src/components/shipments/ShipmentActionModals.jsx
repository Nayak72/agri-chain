import React from 'react'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog'

export function ShipmentLoadDialog({
  open,
  onOpenChange,
  actualWeight,
  setActualWeight,
  actualPackageCount,
  setActualPackageCount,
  onSubmit,
  isPending,
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} aria-label="Verify Cargo Loading" className="glass-dialog border border-stone-200 rounded-2xl p-6 max-w-md w-full shadow-xl">
        <DialogHeader className="mb-4">
          <DialogTitle className="text-lg font-bold text-stone-900">Verify Cargo Loading</DialogTitle>
          <DialogDescription className="text-xs text-stone-500 font-sans">
            Enter verified gross scale weight and package count at loading bay origin.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={onSubmit} className="space-y-4 text-xs font-mono">
          <div className="space-y-1">
            <label htmlFor="ship-loaded-weight" className="text-[10px] text-stone-600 uppercase font-semibold">
              Actual Loaded Weight (KG) *
            </label>
            <input
              id="ship-loaded-weight"
              type="number"
              step="0.001"
              min="0.001"
              required
              value={actualWeight}
              onChange={(e) => setActualWeight(e.target.value)}
              className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634]"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="ship-package-count" className="text-[10px] text-stone-600 uppercase font-semibold">
              Actual Package Count *
            </label>
            <input
              id="ship-package-count"
              type="number"
              min="1"
              step="1"
              required
              value={actualPackageCount}
              onChange={(e) => setActualPackageCount(e.target.value)}
              className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634]"
            />
          </div>

          <div className="flex gap-3 pt-3 border-t border-stone-100">
            <button
              type="button"
              onClick={() => onOpenChange(false)}
              className="flex-1 py-2.5 rounded-lg border border-stone-200 text-stone-700 hover:bg-stone-50 font-medium"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isPending}
              className="flex-1 py-2.5 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white font-bold disabled:opacity-50"
            >
              {isPending ? 'Logging...' : 'Confirm Loaded'}
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function ShipmentCheckpointDialog({
  open,
  onOpenChange,
  checkpointForm,
  setCheckpointForm,
  onSubmit,
  isPending,
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} aria-label="Log Route Checkpoint" className="glass-dialog border border-stone-200 rounded-2xl p-6 max-w-md w-full shadow-xl">
        <DialogHeader className="mb-4">
          <DialogTitle className="text-lg font-bold text-stone-900">Log Route Checkpoint</DialogTitle>
          <DialogDescription className="text-xs text-stone-500 font-sans">
            Record physical milestone transit along corridor route.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={onSubmit} className="space-y-4 text-xs font-mono">
          <div className="space-y-1">
            <label htmlFor="checkpoint-name" className="text-[10px] text-stone-600 uppercase font-semibold">
              Checkpoint / Tollway Name *
            </label>
            <input
              id="checkpoint-name"
              type="text"
              required
              placeholder="e.g. Igatpuri Ghath Checkpoint"
              value={checkpointForm.name}
              onChange={(e) => setCheckpointForm({ ...checkpointForm, name: e.target.value })}
              className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634]"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="checkpoint-city" className="text-[10px] text-stone-600 uppercase font-semibold">
              City *
            </label>
            <input
              id="checkpoint-city"
              type="text"
              required
              placeholder="e.g. Igatpuri"
              value={checkpointForm.city}
              onChange={(e) => setCheckpointForm({ ...checkpointForm, city: e.target.value })}
              className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634]"
            />
          </div>

          <div className="flex gap-3 pt-3 border-t border-stone-100">
            <button
              type="button"
              onClick={() => onOpenChange(false)}
              className="flex-1 py-2.5 rounded-lg border border-stone-200 text-stone-700 hover:bg-stone-50 font-medium"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isPending}
              className="flex-1 py-2.5 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white font-bold disabled:opacity-50"
            >
              {isPending ? 'Logging...' : 'Save Checkpoint'}
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export function ShipmentCancelDialog({
  open,
  onOpenChange,
  reason,
  setReason,
  onConfirm,
  isPending,
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} aria-label="Cancel Shipment" className="glass-dialog border border-stone-200 rounded-2xl p-6 max-w-md w-full shadow-xl">
        <DialogHeader className="mb-4">
          <DialogTitle className="text-lg font-bold text-stone-900">Cancel Shipment</DialogTitle>
          <DialogDescription className="text-xs text-stone-500 font-sans">
            Provide a reason for cancelling this consignment. Cargo custody allocations will be flagged for reconciliation.
          </DialogDescription>
        </DialogHeader>

        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (reason.trim()) onConfirm(reason.trim())
          }}
          className="space-y-4 text-xs font-mono"
        >
          <div className="space-y-1">
            <label htmlFor="ship-cancel-reason" className="text-[10px] text-stone-600 uppercase font-semibold">
              Cancellation Reason *
            </label>
            <input
              id="ship-cancel-reason"
              type="text"
              required
              maxLength={500}
              placeholder="e.g. Mechanical breakdown or Buyer order revoked"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-stone-900 focus:outline-none focus:ring-2 focus:ring-rose-500/20 focus:border-rose-600"
            />
          </div>

          <div className="flex gap-3 pt-3 border-t border-stone-100">
            <button
              type="button"
              onClick={() => onOpenChange(false)}
              className="flex-1 py-2.5 rounded-lg border border-stone-200 text-stone-700 hover:bg-stone-50 font-medium"
            >
              Keep Shipment
            </button>
            <button
              type="submit"
              disabled={!reason.trim() || isPending}
              className="flex-1 py-2.5 rounded-lg bg-rose-700 hover:bg-rose-800 text-white font-bold disabled:opacity-50"
            >
              {isPending ? 'Cancelling...' : 'Confirm Cancel'}
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  )
}
