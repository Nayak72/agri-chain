import apiClient from './client'

function extractListShape(data) {
  if (Array.isArray(data)) {
    return { isArray: true, items: data, total: null }
  }
  if (data && typeof data === 'object' && Array.isArray(data.items)) {
    const rawTotal = data.total
    const parsedTotal =
      rawTotal === null || rawTotal === undefined || rawTotal === ''
        ? null
        : Number(rawTotal)
    const total =
      parsedTotal !== null && Number.isFinite(parsedTotal) && parsedTotal >= 0
        ? parsedTotal
        : null
    return { isArray: false, items: data.items, total }
  }
  throw new Error('Unexpected list response format')
}

function pageSignature(items) {
  return items
    .map((item, idx) => {
      if (item && typeof item === 'object') {
        return (
          item.id ||
          item._id ||
          item.shipment_id ||
          item.order_id ||
          item.booking_id ||
          item.block_id ||
          item.report_id ||
          JSON.stringify(item)
        )
      }
      return `${idx}:${String(item)}`
    })
    .join('|')
}

export async function listRecords(path, params = {}, config = {}) {
  const { maxPages = 50, signal, ...requestConfig } = config || {}

  if (params?.page != null) {
    return apiClient.get(path, { ...requestConfig, signal, params })
  }

  if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > 50) throw new Error("Request individual pages for larger result sets")
  const requestedSize = Number(params?.page_size)
  const pageSize = Number.isFinite(requestedSize) && requestedSize > 0 ? Math.min(100, Math.floor(requestedSize)) : 100
  const records = []
  let previousSignature = null

  for (let page = 1; page <= maxPages; page += 1) {
    if (signal?.aborted) {
      const abortErr = new Error('Request cancelled')
      abortErr.name = 'AbortError'
      abortErr.code = 'ERR_CANCELED'
      throw abortErr
    }

    const response = await apiClient.get(path, {
      ...requestConfig,
      signal,
      params: { ...params, page, page_size: pageSize },
    })

    const { isArray, items, total } = extractListShape(response?.data)

    if (items.length === 0) {
      return {
        ...response,
        data: isArray ? records : { ...response.data, items: records },
      }
    }

    const signature = pageSignature(items)
    if (page > 1 && signature === previousSignature) {
      throw new Error('Repeated pagination page detected')
    }
    previousSignature = signature

    if (items.length > pageSize) throw new Error("Response exceeds requested page size")
    records.push(...items)

    const reachedTotal = total !== null && records.length >= total
    if (items.length < pageSize || reachedTotal) {
      return {
        ...response,
        data: isArray ? records : { ...response.data, items: records },
      }
    }
  }

  throw new Error(`Pagination limit (${maxPages} pages) exceeded for ${path}`)
}
