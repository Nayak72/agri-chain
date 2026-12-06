import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { inventoryApi, warehousesApi, batchesApi } from '../../api/agriculture.api'
import { useAuth } from '../../context/AuthContext'
import { formatWeight, formatDate, getApiError } from '../../utils'
import PageHeader from '../../components/common/PageHeader'

export default function InventoryPage() {
  const client = useQueryClient()
  const { can } = useAuth()
  const canReceive = can('inventory:receive')
  const [tab, setTab] = useState('stock')
  const [error, setError] = useState('')
  const [form, setForm] = useState({ warehouse_id: '', batch_id: '', received_weight_kg: '', accepted_weight_kg: '', damaged_weight_kg: '0', rejected_weight_kg: '0', inspection_result: 'PASSED', packaging_condition: 'GOOD', storage_location: '', cold_storage: false })
  const { data: stock = [], isError: stockError, isLoading: stockLoading, refetch: retryStock } = useQuery({ queryKey: ['inventory'], queryFn: () => inventoryApi.list().then(r => r.data) })
  const { data: receipts = [], isError: receiptsError, isLoading: receiptsLoading, refetch: retryReceipts } = useQuery({ queryKey: ['receipts'], queryFn: () => inventoryApi.receipts().then(r => r.data), enabled: tab === 'receipts' })
  const { data: warehouses = [], isError: warehousesError, isLoading: warehousesLoading, refetch: retryWarehouses } = useQuery({ queryKey: ['warehouses', 'capacity'], queryFn: () => warehousesApi.list({ include_capacity: true }).then(r => r.data), enabled: canReceive })
  const { data: batches = [], isError: batchesError, isLoading: batchesLoading, refetch: retryBatches } = useQuery({ queryKey: ['batches'], queryFn: () => batchesApi.list().then(r => r.data), enabled: canReceive })
  const mutation = useMutation({
    mutationFn: () => inventoryApi.createReceipt(form.warehouse_id, {
      ...form,
      received_weight_kg: Number(form.received_weight_kg), accepted_weight_kg: Number(form.accepted_weight_kg),
      damaged_weight_kg: Number(form.damaged_weight_kg), rejected_weight_kg: Number(form.rejected_weight_kg),
    }),
    onSuccess: () => { setError(''); client.invalidateQueries({ queryKey: ['inventory'] }); client.invalidateQueries({ queryKey: ['receipts'] }); client.invalidateQueries({ queryKey: ['batches'] }); client.invalidateQueries({ queryKey: ['warehouses'] }); setTab('stock') },
    onError: e => setError(getApiError(e, 'Receipt failed').message),
  })
  const update = e => {
    const { name, value } = e.target
    setForm(prev => {
      const next = { ...prev, [name]: value }
      if (name === 'batch_id') {
        const batch = batches.find(b => b.id === value)
        next.received_weight_kg = String(batch?.initial_quantity_kg ?? '')
        next.cold_storage = !!batch?.requires_cold_storage
      }
      if (next.inspection_result === 'FAILED') next.accepted_weight_kg = '0'
      return next
    })
  }
  const sources = tab === 'stock' ? [[stockError, stockLoading, retryStock, 'inventory']] : [
    [receiptsError, receiptsLoading, retryReceipts, 'receipts'],
    [warehousesError, warehousesLoading, retryWarehouses, 'warehouses'],
    [batchesError, batchesLoading, retryBatches, 'batches'],
  ]
  const failed = sources.find(([error]) => error)
  const loading = sources.some(([, pending]) => pending)
  const compatible = warehouses.filter(w => w.is_active && w.remaining_kg >= Number(form.accepted_weight_kg) &&
    (!form.cold_storage || (w.has_refrigeration && w.remaining_cold_kg >= Number(form.accepted_weight_kg))))
  const total = Number(form.accepted_weight_kg) + Number(form.damaged_weight_kg) + Number(form.rejected_weight_kg)
  return <div className="space-y-6 p-6">
    <PageHeader title="Inventory" description="Accepted stock, available stock, cold storage classification and warehouse receipts" />
    <div className="flex gap-2 border-b border-border pb-2">
      <button
        onClick={() => setTab('stock')}
        className={`px-4 py-1.5 rounded-lg text-sm font-medium transition-colors ${tab === 'stock' ? 'bg-forest text-white' : 'glass-control text-stone-600'}`}
      >
        Inventory Stock
      </button>
      <button
        onClick={() => setTab('receipts')}
        className={`px-4 py-1.5 rounded-lg text-sm font-medium transition-colors ${tab === 'receipts' ? 'bg-forest text-white' : 'glass-control text-stone-600'}`}
      >
        Warehouse Receipts
      </button>
    </div>
    {failed && <p role="alert">Unable to load {failed[3]}. <button onClick={() => failed[2]()}>Retry</button></p>}
    {loading && <p>Loading records…</p>}
    {!failed && !loading && tab === 'stock' && stock.length === 0 && <p>No inventory records yet.</p>}
    {!failed && !loading && tab === 'stock' && (
      <div className="overflow-x-auto rounded-xl border border-stone-200 glass-panel-strong shadow-xs">
        <table className="glass-data w-full text-left text-xs font-mono">
          <thead>
            <tr className="border-b border-stone-200 bg-stone-50/75 text-stone-600 uppercase">
              {['Batch ID', 'Warehouse', 'Produce', 'Accepted', 'Available', 'Damaged', 'Rejected', 'Storage Location', 'Cold Classification', 'Shelf Life End'].map(h => (
                <th className="p-3 font-semibold" key={h}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-stone-100 text-stone-800">
            {stock.map(item => (
              <tr className="hover:bg-stone-50/50 transition-colors" key={item.id}>
                <td className="p-3 font-semibold text-stone-900">{item.batch_id}</td>
                <td className="p-3 text-stone-600 truncate max-w-[120px]">{item.warehouse_id}</td>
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
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )}
    {!failed && !loading && tab === 'receipts' && <div className="space-y-5">{canReceive && <form onSubmit={e => { e.preventDefault(); if (Math.abs(Number(form.received_weight_kg) - total) > 0.000001) { setError('Received weight must equal accepted + damaged + rejected'); return } mutation.mutate() }} className="rounded-xl border glass-panel p-5 space-y-3"><h2 className="font-semibold">Record warehouse receipt</h2><select className="glass-control border rounded-xl p-2" required name="warehouse_id" value={form.warehouse_id} onChange={update}><option value="">Choose warehouse</option>{compatible.map(w => <option value={w.id} key={w.id}>{w.name} ({formatWeight(form.cold_storage ? Math.min(w.remaining_kg, w.remaining_cold_kg) : w.remaining_kg)} free)</option>)}</select><select className="glass-control border rounded-xl p-2" required name="batch_id" value={form.batch_id} onChange={update}><option value="">Choose batch</option>{batches.filter(b => ['CREATED', 'HARVESTED'].includes(b.status)).map(b => <option value={b.id} key={b.id}>{b.batch_id}</option>)}</select>{[['received_weight_kg', 'Received kg'], ['accepted_weight_kg', 'Accepted kg'], ['damaged_weight_kg', 'Damaged kg'], ['rejected_weight_kg', 'Rejected kg']].map(([key, label]) => <label className="block" key={key}>{label}<input className="ml-2 border glass-control rounded-xl p-2" type="number" step="0.001" min="0" required readOnly={key === 'received_weight_kg' || (key === 'accepted_weight_kg' && form.inspection_result === 'FAILED')} name={key} value={form[key]} onChange={update} /></label>)}<select className="glass-control border rounded-xl p-2" name="inspection_result" value={form.inspection_result} onChange={update}><option value="PASSED">Passed</option><option value="FAILED">Failed</option></select><input className="border glass-control rounded-xl p-2" name="packaging_condition" value={form.packaging_condition} onChange={update} placeholder="Packaging condition" /><label className="flex items-center gap-2 text-sm"><input type="checkbox" disabled={!!batches.find(b => b.id === form.batch_id)?.requires_cold_storage} checked={form.cold_storage} onChange={e => setForm(prev => ({ ...prev, cold_storage: e.target.checked }))} /> Store accepted goods in cold storage</label><input className="border glass-control rounded-xl p-2" name="storage_location" value={form.storage_location} onChange={update} placeholder="Storage location" required />{error && <p role="alert" className="text-red-700">{error}</p>}<button className="glass-button rounded-xl bg-forest px-4 py-2 text-white disabled:opacity-50" disabled={mutation.isPending || !compatible.some(w => w.id === form.warehouse_id)}>Save receipt</button></form>}<div className="rounded-xl border glass-panel p-4">{receipts.map(r => <div key={r.id} className="border-b py-2">{r.receipt_id} · {r.batch_id} · {formatWeight(r.accepted_weight_kg)} accepted · {r.inspection_result}</div>)}</div></div>}
  </div>
}
