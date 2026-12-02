import apiClient from './client'

export async function listRecords(path, params = {}) {
  if (params.page != null) return apiClient.get(path, { params })
  const pageSize = params.page_size || 100
  const records = []
  for (let page = 1; ; page += 1) {
    const response = await apiClient.get(path, { params: { ...params, page, page_size: pageSize } })
    const items = Array.isArray(response.data) ? response.data : response.data.items
    records.push(...items)
    if (items.length < pageSize || records.length >= response.data.total) {
      return { ...response, data: Array.isArray(response.data) ? records : { ...response.data, items: records } }
    }
  }
}
