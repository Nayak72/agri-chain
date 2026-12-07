import { useQueryClient } from '@tanstack/react-query'
import { VEHICLE_CATEGORIES } from '../../constants/domain'
import { useState, useEffect } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, AlertCircle, Truck, ThermometerSnowflake } from 'lucide-react'
import { freightBookingsApi, ordersApi } from '../../api/commerce.api'
import { batchesApi } from '../../api/agriculture.api'
import { formatApiErrorMessage } from '../../utils'
import { Button } from '../../components/ui/button'
import { Input } from '../../components/ui/input'
import { Select } from '../../components/ui/select'
import { Textarea } from '../../components/ui/textarea'
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from '../../components/ui/card'

export default function FreightBookingCreatePage() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const location = useLocation()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  // Prefill if navigated from Purchase Order
  const poState = location.state || {}

  // Fetch accepted purchase orders
  const poDataQuery = useQuery({
    queryKey: ['accepted-purchase-orders'],
    queryFn: () => ordersApi.list({ status: 'ACCEPTED' }).then(res => res.data),
  })
  const poData = poDataQuery.data
  const bookingsQuery = useQuery({
    queryKey: ['freight-bookings'],
    queryFn: () => freightBookingsApi.list().then(r => r.data),
  })
  const acceptedOrders = (Array.isArray(poData) ? poData : poData?.items || []).filter(order =>
    order.accepted_quantity_kg > 0 && bookingsQuery.isSuccess && !bookingsQuery.data.some(b => b.purchase_order_id === order.id && b.status !== 'CANCELLED'))


  // Fetch batches
  const batchesDataQuery = useQuery({
    queryKey: ['batches-for-booking'],
    queryFn: () => batchesApi.list().then(res => res.data),
  })
  const batchesData = batchesDataQuery.data
  const batches = Array.isArray(batchesData) ? batchesData : batchesData?.items || []

  const [form, setForm] = useState({
    purchase_order_id: '',
    batch_ids: poState.batchId ? [poState.batchId] : [],
    cargo_quantity_kg: poState.cargoWeightKg ? String(poState.cargoWeightKg) : '',
    package_count: '100',
    pickup_city: 'Nashik',
    pickup_state: 'Maharashtra',
    destination_city: 'Bengaluru',
    destination_state: 'Karnataka',
    requested_pickup_date: new Date().toISOString().split('T')[0],
    required_delivery_date: new Date(Date.now() + 86400000 * 2).toISOString().split('T')[0],
    preferred_vehicle_category: 'REFRIGERATED_TRUCK',
    refrigeration_required: true,
    temperature_min: '7.0',
    temperature_max: '13.0',
    packaging_details: 'Standard ventilated agricultural crates on plastic pallets',
  })

  // Handle PO selection
  const handlePoSelect = (poId) => {
    if (!poId) {
      setForm(prev => ({ ...prev, purchase_order_id: '' }))
      return
    }
    const selectedPo = acceptedOrders.find(po => (po.id || po._id) === poId || po.order_id === poId)
    if (selectedPo) {
      const canonicalPoId = selectedPo.id || selectedPo._id
      const linkedBatchIds = selectedPo.batch_id ? [selectedPo.batch_id] : []
      setForm(prev => ({
        ...prev,
        purchase_order_id: canonicalPoId,
        batch_ids: linkedBatchIds,
        cargo_quantity_kg: String(selectedPo.accepted_quantity_kg),
      }))
    }
  }

  // Pre-select if initial PO state is provided
  useEffect(() => {
    if (poState.purchaseOrderId && !form.purchase_order_id && acceptedOrders.length > 0) {
      handlePoSelect(poState.purchaseOrderId)
    }
  }, [poState.purchaseOrderId, acceptedOrders])

  const handleChange = (e) => {
    const value = e.target.type === 'checkbox' ? e.target.checked : e.target.value
    setForm({ ...form, [e.target.name]: value })
  }

  const handleSubmit = async (e) => {
    e.preventDefault()
    setError('')

    if (!acceptedOrders.some(order => order.id === form.purchase_order_id)) {
      setError('Please select an accepted Purchase Order to book freight against.')
      return
    }

    if (!form.batch_ids || form.batch_ids.length === 0) {
      setError('Please assign at least one produce batch for custodial tracking.')
      return
    }

    const cargoQty = parseFloat(form.cargo_quantity_kg)
    if (isNaN(cargoQty) || cargoQty <= 0) {
      setError('Cargo quantity must be a positive number.')
      return
    }

    const pkgCount = parseInt(form.package_count, 10)
    if (isNaN(pkgCount) || pkgCount <= 0) {
      setError('Package count must be at least 1.')
      return
    }

    let tempMin = null
    let tempMax = null
    if (form.refrigeration_required) {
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
        purchase_order_id: form.purchase_order_id.trim(),
        batch_ids: Array.isArray(form.batch_ids) ? form.batch_ids : [form.batch_ids],
        cargo_quantity_kg: cargoQty,
        package_count: pkgCount,
        pickup_city: form.pickup_city.trim(),
        pickup_state: form.pickup_state.trim(),
        destination_city: form.destination_city.trim(),
        destination_state: form.destination_state.trim(),
        requested_pickup_date: form.requested_pickup_date,
        required_delivery_date: form.required_delivery_date,
        preferred_vehicle_category: form.preferred_vehicle_category,
        refrigeration_required: Boolean(form.refrigeration_required),
        temperature_min: tempMin,
        temperature_max: tempMax,
        packaging_details: form.packaging_details ? form.packaging_details.trim() : null,
      }

      const res = await freightBookingsApi.create(payload)
      const newKey = res.data.id || res.data._id || res.data.booking_id
      queryClient.invalidateQueries()
      navigate(`/freight-bookings/${newKey}`)
    } catch (err) {
      console.error('Freight booking creation error:', err)
      setError(formatApiErrorMessage(err, 'Failed to create freight booking.'))
    } finally {
      setLoading(false)
    }
  }

  const prerequisites = [poDataQuery, batchesDataQuery, bookingsQuery]
  const failed = prerequisites.find(query => query.isError)
  if (failed) return <p role="alert">Unable to load registration options. <button onClick={() => failed.refetch()}>Retry</button></p>
  if (prerequisites.some(query => query.isLoading)) return <p>Loading options…</p>

  return (
    <div className="max-w-4xl mx-auto py-4 space-y-6 animate-fade-in-up">
      <Button
        variant="ghost"
        size="sm"
        onClick={() => navigate('/freight-bookings')}
        className="gap-2 text-xs font-mono text-[#526357] hover:text-[#26312A] -ml-2"
      >
        <ArrowLeft className="w-3.5 h-3.5" />
        BOOKINGS_DISPATCH
      </Button>

      <Card className="glass-panel-strong border-[#E1DDD0] shadow-sm">
        <CardHeader className="border-b border-[#ECE7DA] pb-6">
          <div className="flex items-center gap-2 mb-1">
            <span className="w-2 h-2 rounded-full bg-[#B36B21]" />
            <span className="text-[11px] font-mono uppercase tracking-widest text-[#B36B21]">
              Dispatch Request
            </span>
          </div>
          <CardTitle className="text-2xl font-serif font-bold text-[#1B2A20]">
            Request Freight Transportation
          </CardTitle>
          <CardDescription className="text-xs text-[#526357]">
            Publish agricultural freight cargo specifications to the transporter quotation exchange.
          </CardDescription>
        </CardHeader>

        <CardContent className="pt-6">
          {error && (
            <div role="alert" className="mb-6 p-4 rounded-xl bg-red-50 border border-red-200 text-red-800 text-sm flex items-start gap-3">
              <AlertCircle className="w-5 h-5 shrink-0 text-red-600 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-6">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Select Accepted Purchase Order *
                </label>
                <Select
                  required
                  value={form.purchase_order_id}
                  onChange={(e) => handlePoSelect(e.target.value)}
                  className="glass-control border-[#E1DDD0] focus-visible:ring-[#244634]"
                >
                  <option value="">Select accepted order...</option>
                  {acceptedOrders.map(po => (
                    <option key={po.id || po._id} value={po.id || po._id}>
                      {po.order_id} — {po.produce_type} ({po.requested_quantity_kg} kg)
                    </option>
                  ))}
                </Select>
              </div>

              <div className="space-y-1.5">
                <label className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Assigned Produce Batch *
                </label>
                <Select
                  required
                  value={form.batch_ids[0] || ''}
                  onChange={(e) => setForm({ ...form, batch_ids: [e.target.value] })}
                  className="glass-control border-[#E1DDD0] focus-visible:ring-[#244634]"
                >
                  <option value="">Select produce batch...</option>
                  {batches.map(b => (
                    <option key={b.id || b._id} value={b.id || b._id}>
                      {b.batch_id} — {b.produce_type} ({b.harvest_location || 'Field Origin'})
                    </option>
                  ))}
                </Select>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div className="space-y-1.5">
                <label htmlFor="booking-cargo-qty" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Cargo Quantity (KG) *
                </label>
                <Input
                  id="booking-cargo-qty"
                  type="number"
                  step="0.001"
                  min="0.001"
                  required
                  name="cargo_quantity_kg"
                  value={form.cargo_quantity_kg}
                  onChange={handleChange}
                  className="glass-control border-[#E1DDD0] font-mono focus-visible:ring-[#244634]"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="booking-package-count" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Package / Crate Count *
                </label>
                <Input
                  id="booking-package-count"
                  type="number"
                  min="1"
                  required
                  name="package_count"
                  value={form.package_count}
                  onChange={handleChange}
                  className="glass-control border-[#E1DDD0] font-mono focus-visible:ring-[#244634]"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="booking-vehicle-cat" className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Preferred Vehicle Category *
                </label>
                <Select
                  id="booking-vehicle-cat"
                  name="preferred_vehicle_category"
                  value={form.preferred_vehicle_category}
                  onChange={handleChange}
                  className="glass-control border-[#E1DDD0] focus-visible:ring-[#244634]"
                >
                  {VEHICLE_CATEGORIES.map(category => <option key={category} value={category}>{category.replaceAll('_', ' ')}</option>)}
                </Select>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Pickup Date *
                </label>
                <Input
                  type="date"
                  required
                  name="requested_pickup_date"
                  value={form.requested_pickup_date}
                  onChange={handleChange}
                  className="glass-control border-[#E1DDD0] font-mono focus-visible:ring-[#244634]"
                />
              </div>

              <div className="space-y-1.5">
                <label className="text-xs font-mono font-semibold text-[#526357] uppercase tracking-wider">
                  Required Delivery Date *
                </label>
                <Input
                  type="date"
                  required
                  name="required_delivery_date"
                  value={form.required_delivery_date}
                  onChange={handleChange}
                  className="glass-control border-[#E1DDD0] font-mono focus-visible:ring-[#244634]"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-6 p-4 rounded-2xl glass-inset border border-[#ECE7DA]">
              {/* Pickup */}
              <div className="space-y-2.5">
                <div className="text-xs font-mono font-bold text-[#244634] uppercase flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#244634]"></span>
                  Pickup Node Origin
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    type="text"
                    placeholder="City (e.g. Nashik)"
                    name="pickup_city"
                    required
                    value={form.pickup_city}
                    onChange={handleChange}
                    className="glass-control border-[#E1DDD0] text-xs font-sans focus-visible:ring-[#244634]"
                  />
                  <Input
                    type="text"
                    placeholder="State (e.g. Maharashtra)"
                    name="pickup_state"
                    required
                    value={form.pickup_state}
                    onChange={handleChange}
                    className="glass-control border-[#E1DDD0] text-xs font-sans focus-visible:ring-[#244634]"
                  />
                </div>
              </div>

              {/* Destination */}
              <div className="space-y-2.5">
                <div className="text-xs font-mono font-bold text-[#3F7C56] uppercase flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#3F7C56]"></span>
                  Destination Delivery Hub
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    type="text"
                    placeholder="City (e.g. Navi Mumbai)"
                    name="destination_city"
                    required
                    value={form.destination_city}
                    onChange={handleChange}
                    className="glass-control border-[#E1DDD0] text-xs font-sans focus-visible:ring-[#244634]"
                  />
                  <Input
                    type="text"
                    placeholder="State (e.g. Maharashtra)"
                    name="destination_state"
                    required
                    value={form.destination_state}
                    onChange={handleChange}
                    className="glass-control border-[#E1DDD0] text-xs font-sans focus-visible:ring-[#244634]"
                  />
                </div>
              </div>
            </div>

            {/* Cold Chain Specs */}
            <div className="p-4 rounded-2xl bg-[#E8EFE9]/40 border border-[#C3D4C7] space-y-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <ThermometerSnowflake className="w-4 h-4 text-[#3F7C56]" />
                  <span className="text-xs font-mono font-bold text-[#244634] uppercase">
                    Refrigerated Cargo Requirements
                  </span>
                </div>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    name="refrigeration_required"
                    checked={form.refrigeration_required}
                    onChange={handleChange}
                    className="rounded border-[#C3D4C7] text-[#244634] focus:ring-0"
                  />
                  <span className="text-xs font-mono text-[#26312A] font-medium">Active Reefer Mandatory</span>
                </label>
              </div>

              {form.refrigeration_required && (
                <div className="grid grid-cols-2 gap-4">
                  <div className="space-y-1">
                    <label htmlFor="booking-temp-min" className="text-[10px] font-mono text-[#526357] uppercase font-semibold">Min Temperature (°C)</label>
                    <Input
                      id="booking-temp-min"
                      type="number"
                      step="0.1"
                      min="-60"
                      max="60"
                      name="temperature_min"
                      value={form.temperature_min}
                      onChange={handleChange}
                      className="glass-control border-[#E1DDD0] text-xs font-mono focus-visible:ring-[#244634]"
                    />
                  </div>
                  <div className="space-y-1">
                    <label htmlFor="booking-temp-max" className="text-[10px] font-mono text-[#526357] uppercase font-semibold">Max Temperature (°C)</label>
                    <Input
                      id="booking-temp-max"
                      type="number"
                      step="0.1"
                      min="-60"
                      max="60"
                      name="temperature_max"
                      value={form.temperature_max}
                      onChange={handleChange}
                      className="glass-control border-[#E1DDD0] text-xs font-mono focus-visible:ring-[#244634]"
                    />
                  </div>
                </div>
              )}
            </div>

            <div className="pt-4 flex items-center justify-end gap-3 border-t border-[#ECE7DA]">
              <Button
                type="button"
                variant="outline"
                onClick={() => navigate('/freight-bookings')}
                className="glass-control border-[#E1DDD0] text-[#26312A] hover:bg-[#F2EFE7]"
              >
                Cancel
              </Button>
              <Button
                type="submit"
                variant="primary"
                disabled={loading}
                className="bg-[#244634] hover:bg-[#1A3326] text-white shadow-sm"
              >
                {loading ? 'Submitting...' : 'Post Freight Booking Request'}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
