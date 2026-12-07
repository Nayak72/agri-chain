import CarrierProfileGuard from '../../components/common/CarrierProfileGuard'
import { useQueryClient } from '@tanstack/react-query'
import { useQuery } from '@tanstack/react-query'
import { transportersApi } from '../../api/commerce.api'
import { ROLES, isRoleAllowed } from '../../constants/roles'
import { VEHICLE_CATEGORIES, VEHICLE_TYPES } from '../../constants/domain'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, AlertCircle, Truck, ThermometerSnowflake } from 'lucide-react'
import { fleetApi } from '../../api/commerce.api'
import { useAuth } from '../../context/AuthContext'
import { formatApiErrorMessage } from '../../utils'
import { Button } from '../../components/ui/button'
import { Input } from '../../components/ui/input'
import { Select } from '../../components/ui/select'
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from '../../components/ui/card'

export default function VehicleCreatePage() {
  return <CarrierProfileGuard><RegistrationForm /></CarrierProfileGuard>
}

function RegistrationForm() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const { user } = useAuth()
  const isAdmin = isRoleAllowed(user?.role, [ROLES.ADMIN])
  const { data: carriers = [], isError: carrierError } = useQuery({ queryKey: ['transporters'], enabled: isAdmin, queryFn: () => transportersApi.list({ page_size: 100 }).then(r => r.data) })
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const [form, setForm] = useState({
    transporter_id: '',
    registration_number: '',
    category: 'REFRIGERATED_TRUCK',
    vehicle_type: '10T_TRUCK',
    max_payload_kg: '3500',
    refrigeration_available: true,
    temperature_min: '7.0',
    temperature_max: '13.0',
  })

  const handleChange = (e) => {
    const value = e.target.type === 'checkbox' ? e.target.checked : e.target.value
    setForm({ ...form, [e.target.name]: value })
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    setError('')

    const payloadKg = parseFloat(form.max_payload_kg)
    if (isNaN(payloadKg) || payloadKg <= 0) {
      setError('Max payload capacity must be greater than 0 kg.')
      return
    }

    let tempMin = null
    let tempMax = null
    if (form.refrigeration_available) {
      if (form.temperature_min !== '' && form.temperature_min !== null) {
        tempMin = parseFloat(form.temperature_min)
        if (isNaN(tempMin)) {
          setError('Minimum temperature must be a valid number.')
          return
        }
      }
      if (form.temperature_max !== '' && form.temperature_max !== null) {
        tempMax = parseFloat(form.temperature_max)
        if (isNaN(tempMax)) {
          setError('Maximum temperature must be a valid number.')
          return
        }
      }
      if (tempMin === null || tempMax === null || tempMin >= tempMax) {
        setError('Enter both temperature limits with the minimum below the maximum.')
        return
      }
    }

    setLoading(true)

    try {
      const payload = {
        ...(form.transporter_id ? { transporter_id: form.transporter_id } : {}),
        registration_number: form.registration_number.trim().toUpperCase(),
        category: form.category,
        vehicle_type: form.vehicle_type.trim(),
        max_payload_kg: payloadKg,
        refrigeration_available: Boolean(form.refrigeration_available),
        temperature_min: tempMin,
        temperature_max: tempMax,
      }

      await fleetApi.createVehicle(payload)
      queryClient.invalidateQueries()
      navigate('/fleet')
    } catch (err) {
      console.error('Vehicle registration error:', err)
      setError(formatApiErrorMessage(err, 'Failed to register vehicle.'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="max-w-2xl mx-auto py-4 space-y-6 animate-fade-in-up">
      <Button
        variant="ghost"
        size="sm"
        onClick={() => navigate('/fleet')}
        className="gap-2 text-xs font-mono text-[#526357] hover:text-[#26312A] -ml-2"
      >
        <ArrowLeft className="w-3.5 h-3.5" />
        FLEET_INVENTORY
      </Button>

      <Card className="glass-panel-strong border-[#E1DDD0] shadow-sm">
        <CardHeader className="border-b border-[#ECE7DA] pb-6">
          <div className="flex items-center gap-2 mb-1">
            <span className="w-2 h-2 rounded-full bg-[#244634]" />
            <span className="text-[11px] font-mono uppercase tracking-widest text-[#244634]">
              Fleet Asset Enrollment
            </span>
          </div>
          <CardTitle className="text-2xl font-serif font-bold text-[#1B2A20]">
            Register Fleet Vehicle
          </CardTitle>
          <CardDescription className="text-xs text-[#526357]">
            Enroll a commercial freight truck with vehicle registration and fitness credentials.
          </CardDescription>
        </CardHeader>

        <CardContent className="pt-6">
          {error && (
            <div role="alert" className="mb-6 p-4 rounded-xl bg-red-50 border border-red-200 text-red-800 text-sm flex items-start gap-3">
              <AlertCircle className="w-5 h-5 shrink-0 text-red-600 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-6">{isAdmin && <label className="block">Transporter<select required className="block w-full border glass-control rounded-xl p-2" value={form.transporter_id || ''} onChange={e => setForm(prev => ({ ...prev, transporter_id: e.target.value }))}><option value="">Select transporter</option>{carriers.map(t => <option key={t.id} value={t.id}>{t.company_name}</option>)}</select></label>}{carrierError && <p role="alert">Unable to load transporters.</p>}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label htmlFor="vehicle-reg-no" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Vehicle Registration No *
                </label>
                <Input
                  id="vehicle-reg-no"
                  type="text"
                  required
                  name="registration_number"
                  value={form.registration_number}
                  onChange={handleChange}
                  placeholder="MH-15-DC-4421"
                  className="glass-control border-[#E1DDD0] uppercase font-mono focus-visible:ring-[#244634]"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="vehicle-category" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Fleet Category *
                </label>
                <Select
                  id="vehicle-category"
                  name="category"
                  value={form.category}
                  onChange={handleChange}
                  className="glass-control border-[#E1DDD0] focus-visible:ring-[#244634]"
                >
                  {VEHICLE_CATEGORIES.map(category => <option key={category} value={category}>{category.replaceAll('_', ' ')}</option>)}
                </Select>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label htmlFor="vehicle-type" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Vehicle Make / Body Type *
                </label>
                <Select id="vehicle-type" name="vehicle_type" required value={form.vehicle_type} onChange={handleChange}>
                  {VEHICLE_TYPES.map(type => <option key={type} value={type}>{type}</option>)}
                </Select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="vehicle-max-payload" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Max Payload Capacity (KG) *
                </label>
                <Input
                  id="vehicle-max-payload"
                  type="number"
                  min="500"
                  step="0.001"
                  required
                  name="max_payload_kg"
                  value={form.max_payload_kg}
                  onChange={handleChange}
                  placeholder="3500"
                  className="glass-control border-[#E1DDD0] font-mono focus-visible:ring-[#244634]"
                />
              </div>
            </div>

            <div className="p-4 rounded-xl bg-[#E8EFE9]/40 border border-[#C3D4C7] space-y-3">
              <label className="flex items-center gap-3 cursor-pointer">
                <input
                  type="checkbox"
                  name="refrigeration_available"
                  checked={form.refrigeration_available}
                  onChange={handleChange}
                  className="w-4 h-4 rounded border-[#C3D4C7] text-[#244634] focus:ring-0"
                />
                <span className="text-xs font-mono font-semibold text-[#1B2A20]">
                  Vehicle Equipped with Active Refrigeration Unit
                </span>
              </label>

              {form.refrigeration_available && (
                <div className="grid grid-cols-2 gap-4 pt-2 border-t border-[#C3D4C7]/50">
                  <div className="space-y-1">
                    <label htmlFor="vehicle-temp-min" className="text-[10px] font-mono text-[#526357] uppercase font-semibold">Min Temp (°C)</label>
                    <Input
                      id="vehicle-temp-min"
                      type="number"
                      step="0.1"
                      name="temperature_min"
                      value={form.temperature_min}
                      onChange={handleChange}
                      className="glass-control border-[#E1DDD0] text-xs font-mono focus-visible:ring-[#244634]"
                    />
                  </div>
                  <div className="space-y-1">
                    <label htmlFor="vehicle-temp-max" className="text-[10px] font-mono text-[#526357] uppercase font-semibold">Max Temp (°C)</label>
                    <Input
                      id="vehicle-temp-max"
                      type="number"
                      step="0.1"
                      name="temperature_max"
                      value={form.temperature_max}
                      onChange={handleChange}
                      className="glass-control border-[#E1DDD0] text-xs font-mono focus-visible:ring-[#244634]"
                    />
                  </div>
                </div>
              )}
            </div>

            <div className="flex items-center gap-3 pt-4 border-t border-[#ECE7DA]">
              <Button
                type="button"
                variant="outline"
                onClick={() => navigate('/fleet')}
                className="flex-1 glass-control border-[#E1DDD0] text-[#26312A] hover:bg-[#F2EFE7]"
              >
                Cancel
              </Button>
              <Button
                type="submit"
                variant="primary"
                disabled={loading}
                className="flex-1 bg-[#244634] hover:bg-[#1A3326] text-white shadow-sm"
              >
                {loading ? 'Enrolling Asset...' : 'Register Vehicle Asset'}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
