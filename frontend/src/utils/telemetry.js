export function validNumber(value) {
  if (
    value === null ||
    value === undefined ||
    typeof value === 'boolean' ||
    (typeof value === 'string' && !value.trim())
  ) {
    return null
  }
  if (typeof value !== 'number' && typeof value !== 'string') {
    return null
  }
  const num = Number(value)
  return Number.isFinite(num) ? num : null
}

export function formatMetricNumber(value, suffix = '', decimals = 1) {
  const num = validNumber(value)
  return num === null ? '—' : `${num.toFixed(decimals)}${suffix}`
}

export function formatThresholdRange(min, max, suffix = '') {
  const minNum = validNumber(min)
  const maxNum = validNumber(max)
  if (minNum === null || maxNum === null) return '—'
  return `${minNum}${suffix} – ${maxNum}${suffix}`
}

export function parseValidDate(value) {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') {
    return null
  }
  if (typeof value !== 'string' && typeof value !== 'number' && !(value instanceof Date)) {
    return null
  }
  const date = value instanceof Date ? new Date(value.getTime()) : new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

export function formatTelemetryTime(value, fallback = '—') {
  const date = parseValidDate(value)
  if (!date) return fallback
  try {
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return fallback
  }
}

export function extractArrayPayload(payload) {
  if (Array.isArray(payload)) {
    return { items: payload, malformed: false }
  }
  if (payload && typeof payload === 'object' && Array.isArray(payload.items)) {
    return { items: payload.items, malformed: false }
  }
  if (payload === null || payload === undefined) {
    return { items: [], malformed: true }
  }
  return { items: [], malformed: true }
}

export function normalizeReadings(payload) {
  const { items, malformed } = extractArrayPayload(payload)
  let hadInvalidRecords = malformed
  const validItems = []

  for (let i = 0; i < items.length; i += 1) {
    const r = items[i]
    if (!r || typeof r !== 'object' || Array.isArray(r)) {
      hadInvalidRecords = true
      continue
    }
    const temperature = validNumber(r.temperature)
    const humidity = validNumber(r.humidity)
    const timestamp = parseValidDate(r.timestamp)?.toISOString() ?? null
    if (temperature === null && humidity === null) {
      hadInvalidRecords = true
    }
    validItems.push({
      id: r.reading_id || r.id || r._id || `reading-${i}`,
      reading_id: typeof r.reading_id === 'string' && r.reading_id.trim() ? r.reading_id : null,
      shipment_id: typeof r.shipment_id === 'string' ? r.shipment_id : null,
      simulation_id: typeof r.simulation_id === 'string' ? r.simulation_id : null,
      scenario: typeof r.scenario === 'string' ? r.scenario : null,
      sequence: validNumber(r.sequence),
      execution_mode: r.execution_mode ?? null,
      temperature,
      humidity,
      timestamp,
      source: typeof r.source === 'string' && r.source.trim() ? r.source.trim() : 'SIMULATOR',
      is_simulated: r.is_simulated !== false,
      simulated_delay: r.simulated_delay === true,
      produce_type: typeof r.produce_type === 'string' && r.produce_type.trim() ? r.produce_type.trim() : null,
      configured_temp_min: validNumber(r.configured_temp_min),
      configured_temp_max: validNumber(r.configured_temp_max),
      configured_humidity_min: validNumber(r.configured_humidity_min),
      configured_humidity_max: validNumber(r.configured_humidity_max),
      status: typeof r.status === 'string' && r.status.trim() ? r.status.trim() : null,
    })
  }

  // API returns newest first; reverse for chronological display.
  return {
    readings: [...validItems].reverse(),
    malformed: hadInvalidRecords,
  }
}

export function buildChartData(readings) {
  if (!Array.isArray(readings)) return []
  return readings.map((r, idx) => ({
    key: r.id || `reading-${idx}`,
    time: r.timestamp
      ? formatTelemetryTime(r.timestamp, `#${idx + 1}`)
      : r.sequence !== null
        ? `#${r.sequence + 1}`
        : `#${idx + 1}`,
    temperature: r.temperature !== null ? Number(r.temperature.toFixed(1)) : null,
    humidity: r.humidity !== null ? Number(r.humidity.toFixed(1)) : null,
    status: r.status || 'UNKNOWN',
  }))
}

export function normalizeAlerts(payload) {
  const { items, malformed } = extractArrayPayload(payload)
  let hadInvalidRecords = malformed
  const validItems = []

  for (let i = 0; i < items.length; i += 1) {
    const a = items[i]
    if (!a || typeof a !== 'object' || Array.isArray(a)) {
      hadInvalidRecords = true
      continue
    }
    const id = a.id || a._id || a.alert_id
    if (!id) {
      hadInvalidRecords = true
      continue
    }
    validItems.push({
      ...a,
      id: String(id),
      alert_type: typeof a.alert_type === 'string' && a.alert_type.trim() ? a.alert_type : 'EXCURSION',
      severity: typeof a.severity === 'string' && a.severity.trim() ? a.severity : 'WARNING',
      status: typeof a.status === 'string' && a.status.trim() ? a.status : 'ACTIVE',
      observed_value: validNumber(a.observed_value),
      configured_min: validNumber(a.configured_min),
      configured_max: validNumber(a.configured_max),
      created_at: parseValidDate(a.created_at || a.timestamp)?.toISOString() ?? null,
      acknowledged_at: parseValidDate(a.acknowledged_at)?.toISOString() ?? null,
      resolved_at: parseValidDate(a.resolved_at)?.toISOString() ?? null,
    })
  }

  return {
    alerts: validItems,
    malformed: hadInvalidRecords,
  }
}

export function normalizeSessions(payload) {
  const { items, malformed } = extractArrayPayload(payload)
  let hadInvalidRecords = malformed
  const validItems = []

  for (const s of items) {
    if (!s || typeof s !== 'object' || Array.isArray(s) || !s.simulation_id || !s.state) {
      hadInvalidRecords = true
      continue
    }
    validItems.push({
      ...s,
      sequence: validNumber(s.sequence) ?? 0,
      simulated_elapsed_seconds: validNumber(s.simulated_elapsed_seconds) ?? 0,
      playback_speed: validNumber(s.playback_speed) ?? 1,
      interval_seconds: validNumber(s.interval_seconds) ?? 60,
      auto_play: Boolean(s.auto_play),
    })
  }

  return {
    sessions: validItems,
    malformed: hadInvalidRecords,
  }
}
