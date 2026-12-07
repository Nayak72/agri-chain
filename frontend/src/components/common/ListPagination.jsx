export default function ListPagination({ page, setPage, hasNext }) {
  if (page === 1 && !hasNext) return null
  return (
    <nav aria-label="Record pages" className="flex items-center justify-between sm:justify-start gap-3 py-1">
      <button
        type="button"
        disabled={page === 1}
        onClick={() => setPage(page - 1)}
        className="px-3.5 py-2 min-h-[40px] rounded-lg border border-stone-200 glass-control text-xs font-mono font-medium text-stone-700 hover:bg-stone-50 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer transition-colors"
      >
        Previous
      </button>
      <span className="text-xs font-mono text-stone-600 px-1">Page {page}</span>
      <button
        type="button"
        disabled={!hasNext}
        onClick={() => setPage(page + 1)}
        className="px-3.5 py-2 min-h-[40px] rounded-lg border border-stone-200 glass-control text-xs font-mono font-medium text-stone-700 hover:bg-stone-50 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer transition-colors"
      >
        Next
      </button>
    </nav>
  )
}
