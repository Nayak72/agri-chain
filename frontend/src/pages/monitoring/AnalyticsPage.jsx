import React, { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import {
  TrendingUp,
  Truck,
  IndianRupee,
  ShieldCheck,
  Thermometer,
  Clock,
  AlertTriangle,
  CheckCircle2,
  PieChart as PieIcon,
  BarChart3,
  RefreshCw,
  Percent,
  Layers,
  ArrowUpRight
} from 'lucide-react'
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  PieChart,
  Pie,
  Cell,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend
} from 'recharts'
import { useAuth } from '../../context/AuthContext'
import { analyticsApi } from '../../api/analytics.api'
import { formatCurrency, formatRupees } from '../../utils'
import { getApiError } from '../../utils/apiError'
import PageHeader from '../../components/common/PageHeader'

const formatNumberOrDash = (val, suffix = '') => (val === null || val === undefined ? '—' : `${val}${suffix}`)

export default function AnalyticsPage() {
  const [activeTab, setActiveTab] = useState('overview') // 'overview' | 'freight' | 'quality' | 'fleet'
  const [dashboardData, setDashboardData] = useState(null)
  const [freightData, setFreightData] = useState(null)
  const [fleetData, setFleetData] = useState(null)
  const [qualityData, setQualityData] = useState(null)
  const [coldChainData, setColdChainData] = useState(null)
  const [sectionErrors, setSectionErrors] = useState({})
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [lastUpdatedAt, setLastUpdatedAt] = useState(null)

  const { user } = useAuth()
  const showFleet = ['ADMIN', 'TRANSPORTER'].includes(user?.role)
  const showFreight = showFleet || ['BUYER', 'FARMER'].includes(user?.role)
  const pending = useRef(null)

  const fetchAllAnalytics = useCallback(async ({ isManualRefresh = false } = {}) => {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    if (isManualRefresh) setRefreshing(true)
    else setLoading(true)

    const sections = [
      ['dashboard', 'Dashboard', analyticsApi.dashboard, setDashboardData],
      ['quality', 'Quality', analyticsApi.quality, setQualityData],
      ['coldChain', 'Cold chain', analyticsApi.coldChain, setColdChainData],
    ]
    if (showFreight) sections.push(['freight', 'Freight', analyticsApi.freight, setFreightData])
    if (showFleet) sections.push(['fleet', 'Fleet', analyticsApi.fleet, setFleetData])

    const nextErrors = {}
    await Promise.all(sections.map(async ([key, name, fetchFn, setData]) => {
      try {
        const response = await fetchFn({ signal: controller.signal })
        if (!controller.signal.aborted) {
          setData(response.data)
        }
      } catch (err) {
        if (controller.signal.aborted) return
        const info = getApiError(err)
        nextErrors[key] = err.response?.status === 403
          ? `${name} access restricted.`
          : `${info.message || `Unable to load ${name.toLowerCase()} analytics.`}`
      }
    }))

    if (controller.signal.aborted) return
    setSectionErrors(nextErrors)
    if (Object.keys(nextErrors).length < sections.length) {
      setLastUpdatedAt(new Date())
    }
    setLoading(false)
    setRefreshing(false)
  }, [showFreight, showFleet])

  useEffect(() => {
    fetchAllAnalytics()
    return () => pending.current?.abort()
  }, [user?.id, user?.role, fetchAllAnalytics])

  const fleetDistribution = useMemo(() => fleetData ? [
    { name: 'Assigned', value: fleetData.assigned_vehicles ?? 0, color: '#244634' },
    { name: 'Available', value: fleetData.available_vehicles ?? 0, color: '#10b981' },
    { name: 'Maintenance', value: fleetData.maintenance_vehicles ?? 0, color: '#f59e0b' },
  ] : [], [fleetData])

  const coldChainDistribution = useMemo(() => {
    if (!coldChainData) return []
    const rows = [
      { name: 'Normal', value: coldChainData.normal_readings ?? 0, color: '#10b981' },
      { name: 'Warning', value: coldChainData.warning_readings ?? 0, color: '#f59e0b' },
      { name: 'Critical', value: coldChainData.critical_readings ?? 0, color: '#ef4444' },
    ]
    if ((coldChainData.unknown_readings ?? 0) > 0) {
      rows.push({ name: 'Unknown', value: coldChainData.unknown_readings, color: '#64748b' })
    }
    return rows
  }, [coldChainData])

  const qualityCargoData = useMemo(() => qualityData ? [
    { name: 'Accepted Cargo', kg: qualityData.accepted_quantity_kg ?? 0 },
    { name: 'Damaged Cargo', kg: qualityData.damaged_quantity_kg ?? 0 },
    { name: 'Missing Cargo', kg: qualityData.missing_quantity_kg ?? 0 },
    { name: 'Rejected Cargo', kg: qualityData.rejected_quantity_kg ?? 0 },
  ] : [], [qualityData])

  const transporterCostChartData = useMemo(() => freightData?.transporter_wise_cost?.map((item, idx) => ({
    name: item.transporter_name || `Transporter #${idx + 1}`,
    cost: (item.total_cost_paise ?? item.total_cost ?? item.cost ?? 0) / 100,
  })) || [], [freightData])

  const combinedErrors = Object.values(sectionErrors).filter(Boolean).join(' ')

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-6">
      <PageHeader
        breadcrumbs={[
          { label: 'Intelligence', href: '/analytics' },
          { label: 'Analytics' }
        ]}
        title="Supply Chain Analytics & Intelligence"
        description="Operational metrics across contracted freight charges, vehicle fleet availability, simulated cold-chain telemetry, and cargo quality."
        badge={
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-mono font-medium bg-emerald-50 text-emerald-800 border border-emerald-200">
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
            {lastUpdatedAt
              ? `UPDATED ${lastUpdatedAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
              : 'LIVE AGGREGATIONS'}
          </span>
        }
        actions={
          <button
            type="button"
            onClick={() => fetchAllAnalytics({ isManualRefresh: true })}
            disabled={loading || refreshing}
            className="inline-flex items-center gap-2 px-3.5 py-2 text-xs font-mono rounded-lg border border-stone-200 glass-control text-stone-700 hover:bg-stone-50 shadow-xs transition-colors cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${(loading || refreshing) ? 'animate-spin text-stone-400' : 'text-stone-500'}`} />
            <span>{refreshing ? 'Refreshing...' : 'Refresh Analytics'}</span>
          </button>
        }
      />

      {loading && <p className="text-xs font-mono text-stone-500">Loading analytics…</p>}
      {combinedErrors && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700 flex items-center gap-3">
          <AlertTriangle className="h-5 w-5 text-rose-600 shrink-0" />
          <span>{combinedErrors}</span>
        </div>
      )}

      {/* Tabs */}
      <div role="tablist" aria-label="Analytics sections" className="flex items-center gap-2 border-b border-stone-200 pb-3 overflow-x-auto text-xs font-mono">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'overview'}
          onClick={() => setActiveTab('overview')}
          className={`px-4 py-2 rounded-lg font-semibold uppercase tracking-wider transition-colors flex items-center gap-2 cursor-pointer ${
            activeTab === 'overview'
              ? 'bg-[#244634] text-white shadow-xs'
              : 'bg-stone-100 text-stone-600 hover:bg-stone-200/80'
          }`}
        >
          <BarChart3 className="h-4 w-4" />
          Executive Overview
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'freight'}
          hidden={!showFreight}
          onClick={() => setActiveTab('freight')}
          className={`px-4 py-2 rounded-lg font-semibold uppercase tracking-wider transition-colors flex items-center gap-2 cursor-pointer ${
            activeTab === 'freight'
              ? 'bg-[#244634] text-white shadow-xs'
              : 'bg-stone-100 text-stone-600 hover:bg-stone-200/80'
          }`}
        >
          <IndianRupee className="h-4 w-4" />
          Freight & Financials
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'quality'}
          onClick={() => setActiveTab('quality')}
          className={`px-4 py-2 rounded-lg font-semibold uppercase tracking-wider transition-colors flex items-center gap-2 cursor-pointer ${
            activeTab === 'quality'
              ? 'bg-[#244634] text-white shadow-xs'
              : 'bg-stone-100 text-stone-600 hover:bg-stone-200/80'
          }`}
        >
          <Thermometer className="h-4 w-4" />
          Cold-Chain Quality & SLA
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'fleet'}
          hidden={!showFleet}
          onClick={() => setActiveTab('fleet')}
          className={`px-4 py-2 rounded-lg font-semibold uppercase tracking-wider transition-colors flex items-center gap-2 cursor-pointer ${
            activeTab === 'fleet'
              ? 'bg-[#244634] text-white shadow-xs'
              : 'bg-stone-100 text-stone-600 hover:bg-stone-200/80'
          }`}
        >
          <Truck className="h-4 w-4" />
          Fleet & Capacity
        </button>
      </div>

      {/* TAB 1: EXECUTIVE OVERVIEW */}
      {activeTab === 'overview' && (
        dashboardData ? (
          <div className="space-y-6">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="flex items-center justify-between text-stone-500 text-xs font-mono uppercase mb-2">
                  <span>Total Shipments</span>
                  <Truck className="h-4 w-4 text-[#244634]" />
                </div>
                <div className="text-3xl font-bold font-mono text-stone-900">
                  {formatNumberOrDash(dashboardData.total_shipments)}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  {formatNumberOrDash(dashboardData.active_shipments)} active in transit
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="flex items-center justify-between text-stone-500 text-xs font-mono uppercase mb-2">
                  <span>On-Time Delivery</span>
                  <Percent className="h-4 w-4 text-emerald-700" />
                </div>
                <div className="text-3xl font-bold font-mono text-emerald-700">
                  {formatNumberOrDash(dashboardData.on_time_delivery_percentage, '%')}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  Completed: {formatNumberOrDash(dashboardData.completed_shipments)} shipments
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="flex items-center justify-between text-stone-500 text-xs font-mono uppercase mb-2">
                  <span>Avg Transit Duration</span>
                  <Clock className="h-4 w-4 text-purple-700" />
                </div>
                <div className="text-3xl font-bold font-mono text-stone-900">
                  {formatNumberOrDash(dashboardData.average_transit_hours)}
                  {dashboardData.average_transit_hours != null && (
                    <span className="text-sm font-normal text-stone-500 font-sans ml-1">hrs</span>
                  )}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  From dispatch to delivery
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="flex items-center justify-between text-stone-500 text-xs font-mono uppercase mb-2">
                  <span>Delayed Shipments</span>
                  <AlertTriangle className="h-4 w-4 text-amber-600" />
                </div>
                <div className="text-3xl font-bold font-mono text-amber-700">
                  {formatNumberOrDash(dashboardData.delayed_shipments)}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  {formatNumberOrDash(dashboardData.cancelled_shipments)} cancelled
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
                <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 mb-4 flex items-center gap-2 font-mono">
                  <BarChart3 className="h-4 w-4 text-[#244634]" />
                  Shipment Status Distribution
                </h2>
                <div className="h-64 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart
                      data={[
                        { name: 'Active', count: dashboardData.active_shipments ?? 0, fill: '#244634' },
                        { name: 'Completed', count: dashboardData.completed_shipments ?? 0, fill: '#10b981' },
                        { name: 'Delayed', count: dashboardData.delayed_shipments ?? 0, fill: '#f59e0b' },
                        { name: 'Cancelled', count: dashboardData.cancelled_shipments ?? 0, fill: '#ef4444' },
                      ]}
                    >
                      <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                      <XAxis dataKey="name" stroke="#94a3b8" fontSize={11} fontFamily="monospace" />
                      <YAxis stroke="#94a3b8" fontSize={11} fontFamily="monospace" />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: '#ffffff',
                          borderColor: '#e2e8f0',
                          borderRadius: '0.5rem',
                          fontFamily: 'monospace',
                          color: '#0f172a',
                          boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                        }}
                      />
                      <Bar dataKey="count" radius={[4, 4, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>

              <div className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
                <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 mb-4 flex items-center gap-2 font-mono">
                  <Thermometer className="h-4 w-4 text-emerald-700" />
                  Simulated Cold-Chain Telemetry Health
                </h2>
                <div className="h-64 w-full flex items-center justify-center">
                  {coldChainDistribution.some(d => d.value > 0) ? (
                    <ResponsiveContainer width="100%" height="100%">
                      <PieChart>
                        <Pie
                          data={coldChainDistribution.filter(d => d.value > 0)}
                          cx="50%"
                          cy="50%"
                          innerRadius={60}
                          outerRadius={90}
                          paddingAngle={4}
                          dataKey="value"
                        >
                          {coldChainDistribution.filter(d => d.value > 0).map((entry, index) => (
                            <Cell key={`cell-${index}`} fill={entry.color} />
                          ))}
                        </Pie>
                        <Tooltip
                          contentStyle={{
                            backgroundColor: '#ffffff',
                            borderColor: '#e2e8f0',
                            borderRadius: '0.5rem',
                            fontFamily: 'monospace',
                            color: '#0f172a',
                            boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                          }}
                        />
                        <Legend />
                      </PieChart>
                    </ResponsiveContainer>
                  ) : (
                    <div className="text-xs font-mono text-stone-400 text-center">
                      {sectionErrors.coldChain || 'No simulated sensor readings recorded yet.'}
                    </div>
                  )}
                </div>
                {coldChainData && (
                  <div className="mt-3 flex flex-wrap gap-3 text-xs font-mono text-stone-600 border-t border-stone-100 pt-3">
                    <span>Normal Readings: {coldChainData.normal_readings ?? 0}</span>
                    <span>Warning Readings: {coldChainData.warning_readings ?? 0}</span>
                    <span>Critical Readings: {coldChainData.critical_readings ?? 0}</span>
                    <span>Unknown Readings: {coldChainData.unknown_readings ?? 0}</span>
                  </div>
                )}
              </div>
            </div>
          </div>
        ) : !loading && (
          <div className="rounded-xl border border-stone-200 glass-panel p-8 text-center text-xs font-mono text-stone-500">
            {sectionErrors.dashboard || 'Dashboard metrics are unavailable.'}
          </div>
        )
      )}

      {/* TAB 2: FREIGHT & FINANCIALS */}
      {activeTab === 'freight' && showFreight && (
        freightData ? (
          <div className="space-y-6">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Accepted Freight Charges</div>
                <div className="text-2xl font-bold font-mono text-emerald-700">
                  {formatCurrency(freightData.total_accepted_freight_charges_paise ?? freightData.total_freight_expenditure_paise ?? 0)}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  Completed: {formatCurrency(freightData.completed_freight_charges_paise ?? freightData.settled_freight_expenditure_paise ?? 0)} · Active: {formatCurrency(freightData.active_freight_commitments_paise ?? freightData.committed_freight_expenditure_paise ?? 0)}
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Avg Accepted Charge</div>
                <div className="text-2xl font-bold font-mono text-stone-900">
                  {(freightData.average_accepted_freight_charge_paise ?? freightData.average_freight_cost_paise) != null
                    ? formatCurrency(freightData.average_accepted_freight_charge_paise ?? freightData.average_freight_cost_paise)
                    : '—'}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">Per active/completed booking</div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Completed Cost / kg</div>
                <div className="text-2xl font-bold font-mono text-[#244634]">
                  {(freightData.completed_freight_cost_per_kg ?? freightData.freight_cost_per_kg) != null
                    ? `${formatRupees(freightData.completed_freight_cost_per_kg ?? freightData.freight_cost_per_kg)} / kg`
                    : '—'}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">Completed charges / delivered kg</div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Avg Quotation Value</div>
                <div className="text-2xl font-bold font-mono text-purple-700">
                  {freightData.average_quotation_value_paise != null
                    ? formatCurrency(freightData.average_quotation_value_paise)
                    : '—'}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  Cancelled commitments: {formatCurrency(freightData.cancelled_freight_commitments_paise ?? 0)}
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
                <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 mb-4 font-mono">
                  Accepted Carrier Charges by Transporter (INR)
                </h2>
                {transporterCostChartData.length === 0 ? (
                  <div className="py-12 text-center text-xs font-mono text-stone-400 border border-dashed border-stone-200 rounded-xl">
                    No accepted carrier charges recorded
                  </div>
                ) : (
                  <div className="h-72 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={transporterCostChartData}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                        <XAxis dataKey="name" stroke="#94a3b8" fontSize={11} fontFamily="monospace" />
                        <YAxis stroke="#94a3b8" fontSize={11} fontFamily="monospace" tickFormatter={formatRupees} />
                        <Tooltip
                          formatter={(v) => [formatRupees(v), 'Accepted Charges']}
                          contentStyle={{
                            backgroundColor: '#ffffff',
                            borderColor: '#e2e8f0',
                            borderRadius: '0.5rem',
                            fontFamily: 'monospace',
                            color: '#0f172a',
                            boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                          }}
                        />
                        <Bar dataKey="cost" fill="#244634" radius={[4, 4, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                )}
              </div>

              <div className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
                <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 mb-4 font-mono">
                  Top Active & Completed Routes
                </h2>
                {(freightData.route_wise_cost || []).length === 0 ? (
                  <div className="py-12 text-center text-xs font-mono text-stone-400 border border-dashed border-stone-200 rounded-xl">
                    No non-cancelled shipment route volume recorded
                  </div>
                ) : (
                  <div className="space-y-3">
                    {freightData.route_wise_cost.map((route, idx) => (
                      <div key={route.route || idx} className="flex items-center justify-between p-3 rounded-xl glass-inset border border-stone-200 font-mono text-xs">
                        <span className="font-sans font-semibold text-stone-900">{route.route}</span>
                        <span className="text-[#244634]">{route.shipments} shipment(s) · {Number(route.weight_kg || 0).toLocaleString()} kg</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        ) : !loading && (
          <div className="rounded-xl border border-stone-200 glass-panel p-8 text-center text-xs font-mono text-stone-500">
            {sectionErrors.freight || 'Freight analytics are unavailable.'}
          </div>
        )
      )}

      {/* TAB 3: COLD-CHAIN & QUALITY */}
      {activeTab === 'quality' && (
        qualityData ? (
          <div className="space-y-6">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Simulated Cold-Chain Compliance</div>
                <div className="text-2xl font-bold font-mono text-emerald-700">
                  {qualityData.cold_chain_compliance_percentage != null
                    ? `${qualityData.cold_chain_compliance_percentage}%`
                    : '—'}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  {qualityData.cold_chain_compliance_percentage == null ? 'No simulated readings yet' : 'Simulated readings within limits'}
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Damage / Rejection Rate</div>
                <div className="text-2xl font-bold font-mono text-amber-700">
                  {formatNumberOrDash(qualityData.damage_rate_percentage, '%')}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  Rejected: {formatNumberOrDash(qualityData.rejection_rate_percentage, '%')}
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Total Dispatched Cargo</div>
                <div className="text-2xl font-bold font-mono text-stone-900">
                  {formatNumberOrDash(qualityData.total_dispatched_quantity_kg?.toLocaleString(), ' kg')}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  Inspected: {formatNumberOrDash(qualityData.inspected_quantity_kg?.toLocaleString(), ' kg')}
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Simulated Excursions</div>
                <div className="text-2xl font-bold font-mono text-rose-700">
                  {qualityData.temperature_excursion_count ?? 0} Temp · {qualityData.humidity_excursion_count ?? 0} RH
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">
                  Open alerts: {(qualityData.active_temperature_alerts ?? 0) + (qualityData.active_humidity_alerts ?? 0)} · Sim dur: {formatNumberOrDash(qualityData.simulated_excursion_duration_hours, ' hrs')}
                </div>
              </div>
            </div>

            <div className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 mb-4 font-mono">
                Cargo Delivery Acceptance vs Transit Loss (Kilograms)
              </h2>
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={qualityCargoData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                    <XAxis dataKey="name" stroke="#94a3b8" fontSize={11} fontFamily="monospace" />
                    <YAxis stroke="#94a3b8" fontSize={11} fontFamily="monospace" tickFormatter={(v) => `${v}kg`} />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: '#ffffff',
                        borderColor: '#e2e8f0',
                        borderRadius: '0.5rem',
                        fontFamily: 'monospace',
                        color: '#0f172a',
                        boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                      }}
                    />
                    <Bar dataKey="kg" fill="#10b981" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>
        ) : !loading && (
          <div className="rounded-xl border border-stone-200 glass-panel p-8 text-center text-xs font-mono text-stone-500">
            {sectionErrors.quality || 'Quality analytics are unavailable.'}
          </div>
        )
      )}

      {/* TAB 4: FLEET & CAPACITY */}
      {activeTab === 'fleet' && showFleet && (
        fleetData ? (
          <div className="space-y-6">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Fleet Utilization</div>
                <div className="text-2xl font-bold font-mono text-[#244634]">
                  {formatNumberOrDash(fleetData.vehicle_utilization_percentage, '%')}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">Vehicles assigned in missions</div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Total Fleet Size</div>
                <div className="text-2xl font-bold font-mono text-stone-900">
                  {formatNumberOrDash(fleetData.total_vehicles)}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">{formatNumberOrDash(fleetData.available_vehicles)} available</div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Active Drivers</div>
                <div className="text-2xl font-bold font-mono text-purple-700">
                  {formatNumberOrDash(fleetData.total_drivers)}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">{formatNumberOrDash(fleetData.available_drivers)} on duty / standby</div>
              </div>

              <div className="rounded-xl border border-stone-200 glass-metric p-4 shadow-xs">
                <div className="text-xs font-mono uppercase text-stone-500 mb-1">Maintenance Fleet</div>
                <div className="text-2xl font-bold font-mono text-amber-700">
                  {formatNumberOrDash(fleetData.maintenance_vehicles)}
                </div>
                <div className="text-xs text-stone-500 mt-1 font-sans">Depot servicing required</div>
              </div>
            </div>

            <div className="rounded-2xl border border-stone-200 glass-panel-strong p-6 shadow-xs">
              <h2 className="text-sm font-semibold uppercase tracking-wider text-stone-900 mb-4 font-mono">
                Fleet Operational Availability Breakdown
              </h2>
              <div className="h-64 w-full flex items-center justify-center">
                {fleetDistribution.some(f => f.value > 0) ? (
                  <ResponsiveContainer width="100%" height="100%">
                    <PieChart>
                      <Pie
                        data={fleetDistribution.filter(f => f.value > 0)}
                        cx="50%"
                        cy="50%"
                        innerRadius={60}
                        outerRadius={90}
                        paddingAngle={5}
                        dataKey="value"
                      >
                        {fleetDistribution.filter(f => f.value > 0).map((entry, index) => (
                          <Cell key={`cell-${index}`} fill={entry.color} />
                        ))}
                      </Pie>
                      <Tooltip
                        contentStyle={{
                          backgroundColor: '#ffffff',
                          borderColor: '#e2e8f0',
                          borderRadius: '0.5rem',
                          fontFamily: 'monospace',
                          color: '#0f172a',
                          boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.1)',
                        }}
                      />
                      <Legend />
                    </PieChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="text-xs font-mono text-stone-400">No vehicles enrolled in fleet registry</div>
                )}
              </div>
            </div>
          </div>
        ) : !loading && (
          <div className="rounded-xl border border-stone-200 glass-panel p-8 text-center text-xs font-mono text-stone-500">
            {sectionErrors.fleet || 'Fleet analytics are unavailable.'}
          </div>
        )
      )}
    </div>
  )
}
