import React from 'react'
import { Activity, Droplets, ShieldAlert, Thermometer } from 'lucide-react'
import { formatMetricNumber, formatTelemetryTime, formatThresholdRange } from '../../utils/telemetry'

export function TelemetryMetricsGrid({
  activeSession,
  latestStoppedSession,
  latestReading,
  tempMin,
  tempMax,
  humMin,
  humMax,
  readings,
  alertsQuery,
  alerts,
}) {
  const activeCount = Number.isFinite(alertsQuery.data?.activeCount)
    ? alertsQuery.data.activeCount
    : alerts.filter((a) => a.status === 'ACTIVE').length

  return (
    <section aria-label="Telemetry summary" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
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

      <div className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 text-stone-500 text-xs font-mono uppercase mb-2">
          <span className="flex items-center gap-1.5 font-semibold">
            <Activity className="h-4 w-4 text-purple-700" />
            Readings Logged
          </span>
          <span className="text-[10px] text-stone-400">Recent window</span>
        </div>
        <div className="text-2xl font-bold font-mono text-stone-900">{readings.length}</div>
        <div className="text-xs text-stone-500 mt-1 font-sans space-y-0.5">
          <div>Session sequence: {activeSession?.sequence ?? latestStoppedSession?.sequence ?? 0}</div>
          <div>Latest: {latestReading?.timestamp ? formatTelemetryTime(latestReading.timestamp, '—') : '—'}</div>
        </div>
      </div>

      <div className="rounded-xl border border-stone-200 glass-panel-strong p-4 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 text-stone-500 text-xs font-mono uppercase mb-2">
          <span className="flex items-center gap-1.5 font-semibold">
            <ShieldAlert className="h-4 w-4 text-rose-600" />
            Active Excursions
          </span>
          <span className="text-[10px] text-stone-400 font-mono">Ledger-Backed</span>
        </div>
        <div className="text-2xl font-bold font-mono text-rose-700">{activeCount}</div>
        <div className="text-xs text-stone-500 mt-1 font-sans">Total recorded: {alerts.length}</div>
      </div>
    </section>
  )
}
