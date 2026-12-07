import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { inventoryApi, warehousesApi, batchesApi } from '../../api/agriculture.api'
import { useAuth } from '../../context/AuthContext'
import { formatWeight, formatDate, getApiError } from '../../utils'
import PageHeader from '../../components/common/PageHeader'
import StatusBadge from '../../components/common/StatusBadge'

const EMPTY_RECEIPT_FORM = {
  warehouse_id: '',
  batch_id: '',
  received_weight_kg: '',
  accepted_weight_kg: '',
  damaged_weight_kg: '0',
  rejected_weight_kg: '0',
  inspection_result: 'PASSED',
  packaging_condition: 'GOOD',
  storage_location: '',
  cold_storage: false,
}

export default function InventoryPage() {
  const client = useQueryClient()
  const { can } = useAuth()
  const canReceive = can('inventory:receive')
  const [tab, setTab] = useState('stock')
  const [error, setError] = useState('')
  const [form, setForm] = useState(EMPTY_RECEIPT_FORM)

  const { data: stock = [], isError: stockError, isLoading: stockLoading, refetch: retryStock } = useQuery({
    queryKey: ['inventory'],
    queryFn: () => inventoryApi.list().then(r => r.data),
  })
  const { data: receipts = [], isError: receiptsError, isLoading: receiptsLoading, refetch: retryReceipts } = useQuery({
    queryKey: ['receipts'],
    queryFn: () => inventoryApi.receipts().then(r => r.data),
    enabled: tab === 'receipts',
  })
  const { data: batches = [], isError: batchesError, isLoading: batchesLoading, refetch: retryBatches } = useQuery({
    queryKey: ['batches'],
    queryFn: () => batchesApi.list().then(r => r.data),
    enabled: canReceive,
    placeholderData: prev => prev,
  })

  const selectedBatch = batches.find(b => b.id === form.batch_id)

  const { data: warehouses = [], isError: warehousesError, isLoading: warehousesLoading, refetch: retryWarehouses } = useQuery({
    queryKey: ['warehouses', 'capacity', selectedBatch?.produce_type || '', form.cold_storage, form.accepted_weight_kg || '0'],
    queryFn: () => warehousesApi.list({
      include_capacity: true,
      ...(selectedBatch?.produce_type ? { produce_type: selectedBatch.produce_type } : {}),
      ...(form.accepted_weight_kg ? { required_kg: Number(form.accepted_weight_kg) || 0 } : {}),
      cold_storage: form.cold_storage,
    }).then(r => r.data),
    enabled: canReceive,
    placeholderData: prev => prev,
  })

  const mutation = useMutation({
    mutationFn: () => inventoryApi.createReceipt(form.warehouse_id, {
      ...form,
      received_weight_kg: Number(form.received_weight_kg),
      accepted_weight_kg: Number(form.accepted_weight_kg),
      damaged_weight_kg: Number(form.damaged_weight_kg),
      rejected_weight_kg: Number(form.rejected_weight_kg),
    }),
    onSuccess: () => {
      setError('')
      setForm(EMPTY_RECEIPT_FORM)
      client.invalidateQueries({ queryKey: ['inventory'] })
      client.invalidateQueries({ queryKey: ['receipts'] })
      client.invalidateQueries({ queryKey: ['batches'] })
      client.invalidateQueries({ queryKey: ['warehouses'] })
    },
    onError: e => setError(getApiError(e, 'Receipt failed').message),
  })

  const update = e => {
    const { name, value } = e.target
    setError('')
    setForm(prev => {
      if (name === 'batch_id') {
        const batch = batches.find(b => b.id === value)
        const initialQty = batch?.initial_quantity_kg != null ? String(batch.initial_quantity_kg) : ''
        return {
          ...EMPTY_RECEIPT_FORM,
          warehouse_id: prev.warehouse_id,
          batch_id: value,
          received_weight_kg: initialQty,
          accepted_weight_kg: initialQty,
          cold_storage: !!batch?.requires_cold_storage,
        }
      }
      const next = { ...prev, [name]: value }
      if (name === 'inspection_result' && value === 'FAILED') {
        next.accepted_weight_kg = '0'
      }
      return next
    })
  }

  const sources = tab === 'stock'
    ? [[stockError, stockLoading, retryStock, 'inventory']]
    : [
        [receiptsError, receiptsLoading, retryReceipts, 'receipts'],
        [warehousesError, warehousesLoading, retryWarehouses, 'warehouses'],
        [batchesError, batchesLoading, retryBatches, 'batches'],
      ]
  const failed = sources.find(([err]) => err)
  const loading = sources.some(([, pending]) => pending)

  const acceptedNum = Number(form.accepted_weight_kg || 0)
  const compatible = warehouses.filter(w => {
    if (!w.is_active) return false
    if ((w.remaining_kg ?? 0) < acceptedNum) return false
    if (form.cold_storage) {
      if (!w.has_refrigeration || (w.remaining_cold_kg ?? 0) < acceptedNum) return false
      if (w.temperature_compatible === false) return false
    }
    return true
  })
  const selectedWarehouse = warehouses.find(w => w.id === form.warehouse_id)
  const total = Number(form.accepted_weight_kg || 0) + Number(form.damaged_weight_kg || 0) + Number(form.rejected_weight_kg || 0)

  return (
    <div className="space-y-6 p-4 sm:p-6">
      <PageHeader
        eyebrow="Storage Custody"
        title="Inventory & Warehouse Intake"
        description="Accepted stock, available stock, cold-zone temperature compatibility, and warehouse receipts"
      />
      <div role="tablist" aria-label="Inventory sections" className="flex gap-2 border-b border-border pb-2">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'stock'}
          onClick={() => setTab('stock')}
          className={`px-4 py-2 min-h-[40px] rounded-lg text-sm font-medium transition-colors cursor-pointer ${tab === 'stock' ? 'bg-forest text-white' : 'glass-control text-stone-600'}`}
        >
          Inventory Stock
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'receipts'}
          onClick={() => setTab('receipts')}
          className={`px-4 py-2 min-h-[40px] rounded-lg text-sm font-medium transition-colors cursor-pointer ${tab === 'receipts' ? 'bg-forest text-white' : 'glass-control text-stone-600'}`}
        >
          Warehouse Receipts
        </button>
      </div>

      {failed && (
        <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">
          Unable to load {failed[3]}.{' '}
          <button type="button" onClick={() => failed[2]()} className="underline font-semibold ml-1 cursor-pointer">
            Retry
          </button>
        </p>
      )}
      {loading && <p className="text-xs font-mono text-stone-500">Loading records…</p>}

      {!failed && !loading && tab === 'stock' && (
        stock.length === 0 ? (
          <p className="text-sm text-stone-500">No inventory records yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-stone-200 glass-panel-strong shadow-xs">
            <table className="glass-data w-full text-left text-xs font-mono">
              <thead>
                <tr className="border-b border-stone-200 bg-stone-50/75 text-stone-600 uppercase">
                  {['Batch', 'Warehouse', 'Produce', 'Accepted', 'Available', 'Damaged', 'Rejected', 'Location', 'Cold Classification', 'Shelf Life End', 'Status'].map(h => (
                    <th className="p-3 font-semibold" key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100 text-stone-800">
                {stock.map(item => (
                  <tr className="hover:bg-stone-50/50 transition-colors" key={item.id}>
                    <td className="p-3 font-semibold text-stone-900">{item.batch_public_id || item.batch_id}</td>
                    <td className="p-3 text-stone-700 font-sans font-medium">{item.warehouse_name || item.warehouse_id}</td>
                    <td className="p-3 font-medium text-stone-900">{item.produce_type}</td>
                    <td className="p-3 font-semibold">{formatWeight(item.accepted_kg)}</td>
                    <td className="p-3 font-semibold text-emerald-800">{formatWeight(item.available_kg)}</td>
                    <td className="p-3 text-amber-700">{formatWeight(item.damaged_kg || 0)}</td>
                    <td className="p-3 text-rose-700">{formatWeight(item.rejected_kg || 0)}</td>
                    <td className="p-3">{item.storage_location || '—'}</td>
                    <td className="p-3">
                      {item.cold_storage === true ? (
                        <span className="px-2 py-0.5 rounded text-[10px] font-bold bg-cyan-50 text-cyan-800 border border-cyan-200">Refrigerated</span>
                      ) : item.cold_storage === false ? (
                        <span className="px-2 py-0.5 rounded text-[10px] font-medium bg-stone-100 text-stone-700">Ambient</span>
                      ) : (
                        <span className="px-2 py-0.5 rounded text-[10px] font-medium bg-amber-50 text-amber-800 border border-amber-200" title="Legacy item without explicit classification; conservatively treated as cold storage in refrigerated warehouses">
                          Unknown (cold)
                        </span>
                      )}
                    </td>
                    <td className="p-3 text-stone-500 whitespace-nowrap">{formatDate(item.estimated_shelf_life_end)}</td>
                    <td className="p-3"><StatusBadge status={item.status || 'AVAILABLE'} context="inventory" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      )}

      {!failed && !loading && tab === 'receipts' && (
        <div className="space-y-6">
          {canReceive && (
            <form
              onSubmit={e => {
                e.preventDefault()
                if (Math.abs(Number(form.received_weight_kg) - total) > 0.000001) {
                  setError('Received weight must equal accepted + damaged + rejected')
                  return
                }
                mutation.mutate()
              }}
              className="rounded-xl border glass-panel p-5 space-y-4"
            >
              <h2 className="text-base font-semibold text-stone-900">Record warehouse receipt</h2>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="space-y-1">
                  <label htmlFor="receipt-batch-id" className="block text-xs font-mono font-semibold text-stone-700 uppercase">
                    Batch *
                  </label>
                  <select
                    id="receipt-batch-id"
                    className="w-full glass-control border rounded-xl p-2.5 text-sm"
                    required
                    name="batch_id"
                    value={form.batch_id}
                    onChange={update}
                  >
                    <option value="">Choose batch</option>
                    {batches
                      .filter(b => ['CREATED', 'HARVESTED'].includes(b.status))
                      .map(b => (
                        <option value={b.id} key={b.id}>
                          {b.batch_id} · {b.produce_type} ({formatWeight(b.initial_quantity_kg)})
                        </option>
                      ))}
                  </select>
                </div>

                <div className="space-y-1">
                  <label htmlFor="receipt-warehouse-id" className="block text-xs font-mono font-semibold text-stone-700 uppercase">
                    Warehouse *
                  </label>
                  <select
                    id="receipt-warehouse-id"
                    className="w-full glass-control border rounded-xl p-2.5 text-sm"
                    required
                    name="warehouse_id"
                    value={form.warehouse_id}
                    onChange={update}
                  >
                    <option value="">Choose warehouse</option>
                    {compatible.map(w => (
                      <option value={w.id} key={w.id}>
                        {w.name} ({formatWeight(form.cold_storage ? Math.min(w.remaining_kg ?? 0, w.remaining_cold_kg ?? 0) : (w.remaining_kg ?? 0))} free
                        {form.cold_storage && w.compatible_temp_range ? ` · ${w.compatible_temp_range[0]}–${w.compatible_temp_range[1]}°C` : ''})
                      </option>
                    ))}
                  </select>
                  {selectedWarehouse?.temperature_compatible === false && (
                    <p role="alert" className="text-xs text-rose-700 mt-1">
                      {selectedWarehouse.compatibility_reason || 'Warehouse temperature range is incompatible with this commodity.'}
                    </p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
                {[
                  ['received_weight_kg', 'Received kg'],
                  ['accepted_weight_kg', 'Accepted kg'],
                  ['damaged_weight_kg', 'Damaged kg'],
                  ['rejected_weight_kg', 'Rejected kg'],
                ].map(([key, label]) => (
                  <div key={key} className="space-y-1">
                    <label htmlFor={`receipt-${key}`} className="block text-xs font-mono font-semibold text-stone-700 uppercase">
                      {label}
                    </label>
                    <input
                      id={`receipt-${key}`}
                      className="w-full border glass-control rounded-xl p-2 text-sm font-mono"
                      type="number"
                      step="0.001"
                      min="0"
                      required
                      readOnly={key === 'received_weight_kg' || (key === 'accepted_weight_kg' && form.inspection_result === 'FAILED')}
                      name={key}
                      value={form[key]}
                      onChange={update}
                    />
                  </div>
                ))}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <div className="space-y-1">
                  <label htmlFor="receipt-inspection" className="block text-xs font-mono font-semibold text-stone-700 uppercase">
                    Inspection result
                  </label>
                  <select
                    id="receipt-inspection"
                    className="w-full glass-control border rounded-xl p-2 text-sm"
                    name="inspection_result"
                    value={form.inspection_result}
                    onChange={update}
                  >
                    <option value="PASSED">Passed</option>
                    <option value="FAILED">Failed</option>
                  </select>
                </div>

                <div className="space-y-1">
                  <label htmlFor="receipt-packaging" className="block text-xs font-mono font-semibold text-stone-700 uppercase">
                    Packaging condition
                  </label>
                  <input
                    id="receipt-packaging"
                    className="w-full border glass-control rounded-xl p-2 text-sm"
                    name="packaging_condition"
                    value={form.packaging_condition}
                    onChange={update}
                    placeholder="Packaging condition"
                    required
                  />
                </div>

                <div className="space-y-1">
                  <label htmlFor="receipt-location" className="block text-xs font-mono font-semibold text-stone-700 uppercase">
                    Storage location *
                  </label>
                  <input
                    id="receipt-location"
                    className="w-full border glass-control rounded-xl p-2 text-sm"
                    name="storage_location"
                    value={form.storage_location}
                    onChange={update}
                    placeholder="Storage location"
                    required
                  />
                </div>
              </div>

              <label htmlFor="receipt-cold-storage" className="flex items-center gap-2 text-sm text-stone-800">
                <input
                  id="receipt-cold-storage"
                  type="checkbox"
                  disabled={!!selectedBatch?.requires_cold_storage}
                  checked={form.cold_storage}
                  onChange={e => setForm(prev => ({ ...prev, cold_storage: e.target.checked }))}
                />
                Store accepted goods in cold storage
              </label>

              {error && <p role="alert" className="text-red-700 text-sm">{error}</p>}

              <button
                type="submit"
                className="glass-button rounded-xl bg-forest px-4 py-2.5 min-h-[42px] text-white font-medium disabled:opacity-50 cursor-pointer"
                disabled={mutation.isPending || !compatible.some(w => w.id === form.warehouse_id)}
              >
                {mutation.isPending ? 'Saving receipt...' : 'Save receipt'}
              </button>
            </form>
          )}

          <div className="rounded-xl border glass-panel p-4 space-y-2">
            <h3 className="text-sm font-semibold text-stone-900 mb-2">Recent Warehouse Receipts</h3>
            {receipts.length === 0 ? (
              <p className="text-xs font-mono text-stone-500">No warehouse receipts recorded yet.</p>
            ) : (
              receipts.map(r => (
                <div key={r.id} className="border-t first:border-t-0 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
                  <span className="font-semibold text-stone-900">
                    {r.receipt_id} · {r.batch_public_id || r.batch_id} · {r.warehouse_name || r.warehouse_id}
                  </span>
                  <span className="text-stone-700">
                    {formatWeight(r.accepted_weight_kg)} accepted · {r.inspection_result}
                  </span>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  )
}
