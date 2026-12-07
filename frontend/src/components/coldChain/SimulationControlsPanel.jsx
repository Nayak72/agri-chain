import React from 'react'
import { Activity, FastForward, Pause, Play, Radio, Square } from 'lucide-react'
import { getApiError } from '../../utils'
import { SCENARIOS, getShipmentPublicLabel } from '../../hooks/useColdChainController'

export function SimulationControlsPanel({
  workerStatusBadge,
  sessionStatusLabel,
  sessionsQuery,
  selectedShipmentId,
  selectedShipment,
  activeSession,
  latestStoppedSession,
  canSimulateSelected,
  workerSupported,
  workerUnavailable,
  capabilities,
  isMutating,
  triggerMutation,
  controlSessionMutation,
  startSessionMutation,
  nextReadingMutation,
  hasSimulatePermission,
  displayedScenario,
  setDraftScenario,
  draftScenario,
  displayedPlaybackSpeed,
  setDraftPlaybackSpeed,
  draftPlaybackSpeed,
  speedOptions,
  userRole,
}) {
  return (
    <section aria-label="Simulation configuration" className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs space-y-4">
      <div className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center justify-between gap-2 pb-3 border-b border-stone-100">
        <div className="flex items-center gap-2 min-w-0">
          <Activity className="h-4 w-4 text-[#244634] shrink-0" />
          <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 font-mono">
            Simulated Telemetry Generator Controls
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs font-mono min-w-0">
          <span className={`px-2.5 py-0.5 rounded-full border font-semibold ${workerStatusBadge.tone}`}>
            {workerStatusBadge.label}
          </span>
          <span className="px-2.5 py-0.5 rounded-full border border-stone-200 bg-white text-stone-700">
            {sessionStatusLabel}
          </span>
        </div>
      </div>

      {sessionsQuery.isError && selectedShipmentId && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
          <span>
            Failed to load simulation session state: {getApiError(sessionsQuery.error, 'Session request failed').message}
          </span>
          <button
            type="button"
            onClick={() => sessionsQuery.refetch()}
            className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
          >
            Retry session
          </button>
        </div>
      )}

      {activeSession?.auto_error && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 flex items-center justify-between gap-3">
          <span>Auto-play stopped: {activeSession.auto_error}</span>
          {canSimulateSelected && activeSession.state === 'RUNNING' && !activeSession.auto_play && workerSupported && (
            <button
              type="button"
              disabled={isMutating}
              onClick={() =>
                triggerMutation(controlSessionMutation, {
                  shipmentId: selectedShipmentId,
                  simulationId: activeSession.simulation_id,
                  action: 'auto-start',
                })
              }
              className="px-2.5 py-1 rounded border border-rose-200 bg-white font-mono font-semibold text-rose-700 hover:bg-rose-100 shrink-0"
            >
              Retry auto-play
            </button>
          )}
        </div>
      )}

      {workerUnavailable && (
        <div className="rounded-xl border border-amber-200 bg-amber-50/80 p-3 text-xs text-amber-900">
          Automatic background playback is currently unavailable (
          {capabilities?.transactions_supported === false
            ? 'MongoDB replica-set transactions are disabled'
            : 'simulation worker is not running'}
          ). {capabilities?.manual_simulation_available && 'Manual reading simulation remains available.'}
        </div>
      )}

      {hasSimulatePermission ? (
        <>
          {selectedShipment && selectedShipment.status !== 'IN_TRANSIT' && (
            <p className="text-xs text-stone-600 bg-stone-50 border border-stone-200 rounded-lg px-3 py-2">
              Simulation controls are disabled because shipment <strong>{getShipmentPublicLabel(selectedShipment)}</strong> is in{' '}
              <strong>{selectedShipment.status}</strong> status (monitoring only).
            </p>
          )}

          <div className="grid grid-cols-1 md:grid-cols-12 gap-4 items-end">
            <div className="md:col-span-4">
              <label htmlFor="simulation-scenario-select" className="block text-xs font-mono uppercase text-stone-600 font-semibold mb-1.5">
                Simulation Scenario Profile
              </label>
              <select
                id="simulation-scenario-select"
                value={displayedScenario}
                onChange={(e) => setDraftScenario(e.target.value)}
                disabled={Boolean(activeSession) || !canSimulateSelected}
                className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-sm text-stone-900 focus:outline-none focus:ring-2 focus:ring-[#244634]/20 focus:border-[#244634] font-mono disabled:opacity-60"
              >
                {SCENARIOS.map((sc) => (
                  <option key={sc.value} value={sc.value}>
                    {sc.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="md:col-span-2">
              <label htmlFor="playback-speed-select" className="block text-xs font-mono uppercase text-stone-600 font-semibold mb-1.5">
                Playback speed
              </label>
              <select
                id="playback-speed-select"
                value={String(displayedPlaybackSpeed)}
                disabled={Boolean(activeSession) || !canSimulateSelected}
                onChange={(e) => setDraftPlaybackSpeed(Number(e.target.value))}
                className="w-full glass-control border border-stone-200 rounded-lg px-3 py-2 text-sm font-mono disabled:opacity-60"
              >
                {speedOptions.map((spd) => (
                  <option key={spd} value={String(spd)}>
                    {spd}×
                  </option>
                ))}
              </select>
            </div>

            <div className="md:col-span-6 flex flex-wrap items-center gap-2">
              {!activeSession ? (
                <>
                  <button
                    type="button"
                    onClick={() =>
                      triggerMutation(startSessionMutation, {
                        shipmentId: selectedShipmentId,
                        scenario: draftScenario,
                        playbackSpeed: draftPlaybackSpeed,
                        autoPlay: false,
                      })
                    }
                    disabled={isMutating || !canSimulateSelected}
                    className="glass-control rounded-lg border border-stone-200 bg-white hover:bg-stone-50 px-3 py-2 text-xs font-mono font-semibold text-stone-900 disabled:opacity-50 inline-flex items-center gap-1.5"
                  >
                    <Play className="h-3.5 w-3.5 text-[#244634]" />
                    <span>{startSessionMutation.isPending && !startSessionMutation.variables?.autoPlay ? 'Starting…' : 'Start manual simulation'}</span>
                  </button>

                  <button
                    type="button"
                    onClick={() =>
                      triggerMutation(startSessionMutation, {
                        shipmentId: selectedShipmentId,
                        scenario: draftScenario,
                        playbackSpeed: draftPlaybackSpeed,
                        autoPlay: true,
                      })
                    }
                    disabled={isMutating || !canSimulateSelected || !workerSupported}
                    title={!workerSupported ? 'Background worker unavailable' : 'Create session and start automatic playback'}
                    className="rounded-lg bg-[#244634] hover:bg-[#1b3527] text-white px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                  >
                    <Radio className="h-3.5 w-3.5" />
                    <span>{startSessionMutation.isPending && startSessionMutation.variables?.autoPlay ? 'Starting…' : 'Start automatic simulation'}</span>
                  </button>
                </>
              ) : (
                <>
                  {activeSession.state === 'RUNNING' && (
                    <button
                      type="button"
                      onClick={() =>
                        triggerMutation(controlSessionMutation, {
                          shipmentId: selectedShipmentId,
                          simulationId: activeSession.simulation_id,
                          action: 'pause',
                        })
                      }
                      disabled={isMutating || !canSimulateSelected}
                      className="glass-control rounded-lg border border-stone-200 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                    >
                      <Pause className="h-3.5 w-3.5" />
                      <span>{controlSessionMutation.isPending && controlSessionMutation.variables?.action === 'pause' ? 'Pausing…' : 'Pause'}</span>
                    </button>
                  )}

                  {activeSession.state === 'PAUSED' && (
                    <button
                      type="button"
                      onClick={() =>
                        triggerMutation(controlSessionMutation, {
                          shipmentId: selectedShipmentId,
                          simulationId: activeSession.simulation_id,
                          action: 'resume',
                        })
                      }
                      disabled={isMutating || !canSimulateSelected}
                      className="glass-control rounded-lg border border-stone-200 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                    >
                      <Play className="h-3.5 w-3.5" />
                      <span>{controlSessionMutation.isPending && controlSessionMutation.variables?.action === 'resume' ? 'Resuming…' : 'Resume'}</span>
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() =>
                      triggerMutation(controlSessionMutation, {
                        shipmentId: selectedShipmentId,
                        simulationId: activeSession.simulation_id,
                        action: 'stop',
                      })
                    }
                    disabled={isMutating || !selectedShipmentId}
                    className="glass-control rounded-lg border border-rose-200 text-rose-800 hover:bg-rose-50 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50 inline-flex items-center gap-1.5"
                  >
                    <Square className="h-3.5 w-3.5" />
                    <span>{controlSessionMutation.isPending && controlSessionMutation.variables?.action === 'stop' ? 'Stopping…' : 'Stop'}</span>
                  </button>

                  {activeSession.state === 'RUNNING' && (
                    <button
                      type="button"
                      onClick={() =>
                        triggerMutation(controlSessionMutation, {
                          shipmentId: selectedShipmentId,
                          simulationId: activeSession.simulation_id,
                          action: activeSession.auto_play ? 'auto-stop' : 'auto-start',
                        })
                      }
                      disabled={isMutating || !canSimulateSelected || (!activeSession.auto_play && !workerSupported)}
                      className="glass-control rounded-lg border border-stone-200 px-3 py-2 text-xs font-mono font-semibold disabled:opacity-50"
                    >
                      {activeSession.auto_play ? 'Stop auto-play' : 'Start auto-play'}
                    </button>
                  )}
                </>
              )}

              {activeSession?.state === 'RUNNING' && !activeSession.auto_play && (
                <button
                  type="button"
                  onClick={() =>
                    triggerMutation(nextReadingMutation, {
                      shipmentId: selectedShipmentId,
                      scenario: displayedScenario,
                      sessionId: activeSession?.simulation_id || null,
                    })
                  }
                  disabled={isMutating || !canSimulateSelected}
                  title="Generate single reading"
                  className="px-3 py-2 rounded-lg bg-stone-100 hover:bg-stone-200 disabled:opacity-50 text-stone-700 border border-stone-200 text-xs font-mono font-semibold uppercase flex items-center gap-1.5 transition-colors"
                >
                  <FastForward className="h-3.5 w-3.5" />
                  <span>{nextReadingMutation.isPending ? 'Simulating…' : 'Simulate reading'}</span>
                </button>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-4 text-xs font-mono text-stone-600 pt-1">
            {activeSession ? (
              <>
                <span>Session: <strong className="text-stone-900">{activeSession.simulation_id}</strong></span>
                <span>Scenario: <strong className="text-stone-900">{activeSession.scenario}</strong></span>
                <span>Sequence: <strong className="text-stone-900">{activeSession.sequence}</strong> readings</span>
                <span>Elapsed: <strong className="text-stone-900">{activeSession.simulated_elapsed_seconds}s</strong> simulated</span>
                <span>
                  Mode:{' '}
                  <strong className="text-stone-900">
                    {activeSession.auto_play ? `Automatic (${activeSession.playback_speed}×)` : `Manual (${activeSession.playback_speed}×)`}
                  </strong>
                </span>
              </>
            ) : latestStoppedSession ? (
              <span>
                Last session ({latestStoppedSession.simulation_id}) — <strong>Stopped</strong> ({latestStoppedSession.scenario} ·{' '}
                {latestStoppedSession.sequence} readings · {latestStoppedSession.simulated_elapsed_seconds}s simulated)
              </span>
            ) : (
              <span>Configure scenario and playback speed, then start manual or automatic simulation.</span>
            )}
          </div>
        </>
      ) : (
        <div className="text-xs font-mono text-stone-600 flex flex-wrap items-center gap-4">
          <span>Read-only monitoring view ({userRole || 'Viewer'}).</span>
          {activeSession && (
            <span>
              Active session: <strong>{activeSession.scenario}</strong> · {sessionStatusLabel} · {activeSession.sequence} readings ·{' '}
              {activeSession.simulated_elapsed_seconds}s simulated
            </span>
          )}
        </div>
      )}
    </section>
  )
}
