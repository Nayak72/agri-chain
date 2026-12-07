import React from 'react'
import { Thermometer } from 'lucide-react'
import { formatWeight } from '../../utils'

export function ShipmentAssetsSidebar({ shipment, shipmentKey, onOpenColdChain }) {
  return (
    <div className="space-y-6">
      <div className="glass-panel border border-stone-200 rounded-2xl p-6 shadow-sm space-y-4">
        <h3 className="text-xs font-mono text-stone-500 uppercase tracking-widest font-semibold">
          Assigned Assets
        </h3>
        <div className="space-y-3 font-mono text-xs">
          {shipment.transporter_name && (
            <div className="p-3.5 rounded-xl glass-inset border border-stone-200">
              <span className="text-[10px] text-stone-500 uppercase block font-sans">Carrier Transporter</span>
              <span className="text-stone-900 font-bold text-sm font-sans">{shipment.transporter_name}</span>
            </div>
          )}
          <div className="p-3.5 rounded-xl glass-inset border border-stone-200">
            <span className="text-[10px] text-stone-500 uppercase block font-sans">Fleet Vehicle</span>
            <span className="text-stone-900 font-bold text-sm">{shipment.vehicle_registration || 'Unavailable'}</span>
          </div>
          <div className="p-3.5 rounded-xl glass-inset border border-stone-200">
            <span className="text-[10px] text-stone-500 uppercase block font-sans">Commercial Driver</span>
            <span className="text-stone-900 font-bold text-sm">{shipment.driver_name || 'Unavailable'}</span>
          </div>
          <div className="p-3.5 rounded-xl glass-inset border border-stone-200">
            <span className="text-[10px] text-stone-500 uppercase block font-sans">Planned cargo weight</span>
            <span className="text-emerald-700 font-bold text-sm">{formatWeight(shipment.cargo_quantity_kg)}</span>
          </div>
          {shipment.loaded_weight_kg != null && (
            <div className="p-3.5 rounded-xl glass-inset border border-stone-200">
              <span className="text-[10px] text-stone-500 uppercase block font-sans">Loaded weight</span>
              <span className="text-emerald-700 font-bold text-sm">{formatWeight(shipment.loaded_weight_kg)}</span>
            </div>
          )}
        </div>
      </div>

      <div className="glass-panel-strong border border-emerald-200 rounded-2xl p-6 shadow-sm relative overflow-hidden space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-[10px] font-mono px-2 py-0.5 bg-emerald-50 text-emerald-800 rounded border border-emerald-200 uppercase tracking-wider font-bold">
            SIMULATED TELEMETRY
          </span>
          <span className="flex h-2 w-2 rounded-full bg-emerald-600 animate-ping" />
        </div>
        <h3 className="text-sm font-bold text-stone-900 font-sans">Cold-Chain Datalogger</h3>
        <p className="text-xs text-stone-500 leading-relaxed font-sans">
          Simulated temperature and humidity readings for this consignment. No physical sensors are connected.
        </p>
        <button
          type="button"
          onClick={() => onOpenColdChain(shipmentKey)}
          className="w-full py-2.5 rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white font-mono text-xs font-bold transition-all text-center flex items-center justify-center gap-2"
        >
          <Thermometer className="w-4 h-4 text-emerald-300" />
          <span>Launch Telemetry Monitor →</span>
        </button>
      </div>
    </div>
  )
}
