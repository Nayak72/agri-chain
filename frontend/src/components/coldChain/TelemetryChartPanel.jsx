import React from 'react'
import { Activity, AlertTriangle, Radio, RefreshCw } from 'lucide-react'
import {
  ResponsiveContainer,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ReferenceLine,
} from 'recharts'
import ChartErrorBoundary from '../common/ChartErrorBoundary'
import { getApiError } from '../../utils'

export function TelemetryChartPanel({
  capabilities,
  activeSession,
  historySession,
  setHistorySession,
  readingPage,
  setReadingPage,
  parsedSessions,
  latestReading,
  readingsQuery,
  sessionsQuery,
  parsedReadings,
  readings,
  chartData,
  hasValidChartPoints,
  selectedShipmentId,
  tempMin,
  tempMax,
}) {
  const mixedSessions = new Set(readings.map((r) => r.simulation_id || r.scenario || 'historical')).size > 1

  return (
    <section aria-label="Telemetry chart" className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-4 pb-3 border-b border-stone-100">
        <div>
          <h2 className="text-base font-semibold text-stone-900 flex items-center gap-2">
            <Activity className="h-4 w-4 text-[#244634]" />
            Simulated Sensor Readings (Temperature &amp; Humidity)
          </h2>
          <p className="text-xs text-stone-500 mt-0.5">
            Simulated telemetry against produce handling envelopes
          </p>
        </div>
        <div className="flex items-center gap-4 text-xs font-mono">
          <span className="flex items-center gap-1.5 text-cyan-700 font-semibold">
            <span className="h-2 w-2 rounded-full bg-cyan-600 inline-block" /> Temp (°C)
          </span>
          <span className="flex items-center gap-1.5 text-emerald-700 font-semibold">
            <span className="h-2 w-2 rounded-full bg-emerald-600 inline-block" /> Humidity (%)
          </span>
        </div>
      </div>

      {capabilities?.manual_simulation_available === false && (
        <p className="text-xs font-mono text-amber-800 mb-2">
          Simulation requires transaction support and an eligible operator account.
        </p>
      )}
      {activeSession?.started_at && (
        <p className="text-xs font-mono text-stone-500 mb-2">
          Session started {new Date(activeSession.started_at).toLocaleString()}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-3 mb-4 text-xs font-mono">
        <label className="flex items-center gap-2 text-stone-700 font-semibold">
          Telemetry history
          <select
            className="max-w-full glass-control border border-stone-200 rounded-lg px-2.5 py-1.5 font-normal text-stone-900"
            value={historySession}
            onChange={(e) => {
              setHistorySession(e.target.value)
              setReadingPage(1)
            }}
          >
            <option value="current">Current session</option>
            <option value="all">All shipment readings</option>
            {parsedSessions.sessions.map((session) => (
              <option key={session.simulation_id} value={session.simulation_id}>
                {session.scenario} · {session.simulation_id}
              </option>
            ))}
          </select>
        </label>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={readingPage === 1}
            onClick={() => setReadingPage((p) => p - 1)}
            className="px-2.5 py-1 rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 disabled:opacity-40"
          >
            Previous readings
          </button>
          <button
            type="button"
            disabled={readings.length < 60}
            onClick={() => setReadingPage((p) => p + 1)}
            className="px-2.5 py-1 rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 disabled:opacity-40"
          >
            Older readings
          </button>
        </div>
      </div>

      {latestReading && (
        <p className="text-xs font-mono text-stone-500 mb-3">
          {latestReading.simulation_id || 'Historical reading without a session'} · {latestReading.scenario} · Sequence{' '}
          {latestReading.sequence} · {latestReading.execution_mode || 'Historical mode unspecified'}
        </p>
      )}

      {readingsQuery.isError && (
        <div role="alert" className="mb-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
          <span>
            Failed to refresh sensor readings: {getApiError(readingsQuery.error, 'Readings request failed').message}
            {readings.length > 0 ? ' (showing last loaded telemetry)' : ''}
          </span>
          <button
            type="button"
            onClick={() => readingsQuery.refetch()}
            className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
          >
            Retry readings
          </button>
        </div>
      )}

      {parsedReadings.malformed && (
        <div role="status" className="mb-4 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          Some telemetry records contained missing or non-numeric fields and are shown as unavailable points.
        </div>
      )}

      {(sessionsQuery.isPending || readingsQuery.isLoading) && readings.length === 0 ? (
        <div className="h-72 flex flex-col items-center justify-center text-stone-500 border border-dashed border-stone-200 rounded-xl">
          <RefreshCw className="h-6 w-6 animate-spin text-stone-400 mb-2" />
          <p className="text-xs font-mono">Loading sensor telemetry…</p>
        </div>
      ) : readingsQuery.isError && readings.length === 0 ? (
        <div className="h-72 flex flex-col items-center justify-center text-rose-700 border border-dashed border-rose-200 bg-rose-50/30 rounded-xl">
          <AlertTriangle className="h-7 w-7 text-rose-500 mb-2" />
          <p className="text-sm font-mono">Unable to load sensor readings</p>
        </div>
      ) : chartData.length === 0 ? (
        <div className="h-72 flex flex-col items-center justify-center text-stone-400 border border-dashed border-stone-200 rounded-xl">
          <Radio className="h-8 w-8 text-stone-300 mb-2" />
          <p className="text-sm font-mono text-stone-600">No readings generated yet for this shipment</p>
          <p className="text-xs text-stone-400 mt-1 font-sans">
            Select an in-transit shipment and start a manual or automatic simulation to generate sensor data.
          </p>
        </div>
      ) : mixedSessions ? (
        <div className="overflow-x-auto">
          <table className="glass-data w-full text-left text-xs font-mono">
            <thead>
              <tr className="border-b border-stone-200 text-stone-500 uppercase bg-stone-50/75">
                <th className="py-2 px-3">Session</th>
                <th className="py-2 px-3">Scenario</th>
                <th className="py-2 px-3">Sequence</th>
                <th className="py-2 px-3">Temperature °C</th>
                <th className="py-2 px-3">Humidity %</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-100">
              {readings.map((r) => (
                <tr key={r.id || r.reading_id}>
                  <td className="py-2 px-3">{r.simulation_id || 'Historical'}</td>
                  <td className="py-2 px-3">{r.scenario}</td>
                  <td className="py-2 px-3">{r.sequence}</td>
                  <td className="py-2 px-3">{r.temperature}</td>
                  <td className="py-2 px-3">{r.humidity}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : !hasValidChartPoints ? (
        <div className="h-72 flex flex-col items-center justify-center text-amber-800 border border-dashed border-amber-200 bg-amber-50/40 rounded-xl p-6 text-center">
          <AlertTriangle className="h-7 w-7 text-amber-600 mb-2" />
          <p className="text-sm font-mono">Telemetry records contain no valid numeric sensor values to plot</p>
        </div>
      ) : (
        <ChartErrorBoundary resetKey={selectedShipmentId}>
          <div className="h-80 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 10, right: 30, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                <XAxis dataKey="time" stroke="#94a3b8" fontSize={11} fontFamily="monospace" tickLine={false} />
                <YAxis
                  yAxisId="temp"
                  stroke="#0284c7"
                  fontSize={11}
                  fontFamily="monospace"
                  domain={[-5, 35]}
                  tickFormatter={(v) => `${v}°C`}
                />
                <YAxis
                  yAxisId="humidity"
                  orientation="right"
                  stroke="#16a34a"
                  fontSize={11}
                  fontFamily="monospace"
                  domain={[0, 100]}
                  tickFormatter={(v) => `${v}%`}
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#ffffff',
                    borderColor: '#e2e8f0',
                    borderRadius: '0.75rem',
                    color: '#0f172a',
                    fontFamily: 'monospace',
                    fontSize: '12px',
                    boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                  }}
                />
                <Legend />
                {tempMax !== null && (
                  <ReferenceLine
                    yAxisId="temp"
                    y={tempMax}
                    stroke="#ef4444"
                    strokeDasharray="4 4"
                    label={{ value: `Safe maximum (${tempMax}°C)`, fill: '#ef4444', fontSize: 10, position: 'top' }}
                  />
                )}
                {tempMin !== null && (
                  <ReferenceLine
                    yAxisId="temp"
                    y={tempMin}
                    stroke="#3b82f6"
                    strokeDasharray="4 4"
                    label={{ value: `Safe minimum (${tempMin}°C)`, fill: '#3b82f6', fontSize: 10, position: 'bottom' }}
                  />
                )}
                <Line
                  yAxisId="temp"
                  type="monotone"
                  dataKey="temperature"
                  name="Temperature (°C)"
                  stroke="#0284c7"
                  strokeWidth={2}
                  dot={{ r: 2, fill: '#0284c7' }}
                  activeDot={{ r: 5 }}
                  connectNulls={false}
                  isAnimationActive={false}
                />
                <Line
                  yAxisId="humidity"
                  type="monotone"
                  dataKey="humidity"
                  name="Humidity (%)"
                  stroke="#16a34a"
                  strokeWidth={2}
                  dot={{ r: 2, fill: '#16a34a' }}
                  activeDot={{ r: 5 }}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </ChartErrorBoundary>
      )}
    </section>
  )
}
