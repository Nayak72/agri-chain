export default function ListPagination({ page, setPage, hasNext }) {
  if (page === 1 && !hasNext) return null
  return <nav aria-label="Record pages" className="flex items-center gap-4">
    <button disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</button>
    <span>Page {page}</span>
    <button disabled={!hasNext} onClick={() => setPage(page + 1)}>Next</button>
  </nav>
}
