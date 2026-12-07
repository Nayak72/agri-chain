import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { warehousesApi } from '../../api/agriculture.api'
import { getApiError } from '../../utils'
import PageHeader from '../../components/common/PageHeader'

const FIELD_DEFS = [
  { key: 'name', label: 'Name', type: 'text', required: true },
  { key: 'city', label: 'City', type: 'text', required: true },
  { key: 'state', label: 'State', type: 'text', required: true },
  { key: 'capacity_kg', label: 'Capacity (kg)', type: 'number', step: '0.001', min: '0.001', required: true },
  { key: 'cold_storage_capacity_kg', label: 'Cold storage capacity (kg)', type: 'number', step: '0.001', min: '0', required: false },
  { key: 'temperature_range_min', label: 'Minimum Temperature (°C)', type: 'number', step: '0.1', min: '-60', max: '60', requiredWhenCold: true },
  { key: 'temperature_range_max', label: 'Maximum Temperature (°C)', type: 'number', step: '0.1', min: '-60', max: '60', requiredWhenCold: true },
]

export default function WarehouseCreatePage() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [form, setForm] = useState({ name: '', city: '', state: '', capacity_kg: '', cold_storage_capacity_kg: '0', has_refrigeration: false, temperature_range_min: '', temperature_range_max: '' })
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const submit = async e => {
    e.preventDefault()
    setLoading(true)
    setError('')
    try {
      const payload = {
        ...form,
        capacity_kg: Number(form.capacity_kg),
        cold_storage_capacity_kg: Number(form.cold_storage_capacity_kg || 0),
        temperature_range_min: form.temperature_range_min === '' ? null : Number(form.temperature_range_min),
        temperature_range_max: form.temperature_range_max === '' ? null : Number(form.temperature_range_max),
      }
      const { data } = await warehousesApi.create(payload)
      queryClient.invalidateQueries()
      navigate(`/warehouses/${data.id}`)
    } catch (err) {
      setError(getApiError(err, 'Warehouse creation failed').message)
    } finally {
      setLoading(false)
    }
  }
  return (
    <div className="max-w-2xl mx-auto p-6 space-y-5">
      <PageHeader title="Register warehouse" />
      <form onSubmit={submit} className="rounded-xl border glass-panel p-5 space-y-4">
        {FIELD_DEFS.map(({ key, label, type, step, min, max, required, requiredWhenCold }) => {
          const inputId = `wh-${key}`
          return (
            <div key={key} className="space-y-1">
              <label htmlFor={inputId} className="block text-xs font-mono font-semibold text-stone-700">
                {label}{(required || (requiredWhenCold && form.has_refrigeration)) ? ' *' : ''}
              </label>
              <input
                id={inputId}
                className="block w-full border glass-control rounded-xl p-2"
                type={type}
                step={step}
                min={min}
                max={max}
                name={key}
                value={form[key]}
                onChange={e => setForm(prev => ({ ...prev, [key]: e.target.value }))}
                required={required || (requiredWhenCold && form.has_refrigeration)}
              />
            </div>
          )
        })}
        <label htmlFor="wh-has-refrigeration" className="flex items-center gap-2 text-sm text-stone-800">
          <input
            id="wh-has-refrigeration"
            type="checkbox"
            checked={form.has_refrigeration}
            onChange={e => setForm(prev => ({ ...prev, has_refrigeration: e.target.checked }))}
          />
          Refrigeration available
        </label>
        {error && <p role="alert" className="text-red-700 text-sm">{error}</p>}
        <button type="submit" disabled={loading} className="glass-button rounded-xl bg-forest px-4 py-2 text-white disabled:opacity-50 cursor-pointer">
          {loading ? 'Saving...' : 'Save warehouse'}
        </button>
      </form>
    </div>
  )
}
