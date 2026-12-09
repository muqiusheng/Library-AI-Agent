import { apiClient, type ApiEnvelope } from './client'

export type CatalogSearchField = 'all' | 'title' | 'author' | 'isbn'

export interface CatalogBook {
  book_id: string
  title: string
  responsible_person: string | null
  isbn: string | null
  publisher: string | null
  publication_year: number | null
  cover_url?: string | null
  holdings_count: number
  available_count: number
}

export interface CatalogSearchParams {
  q: string
  field: CatalogSearchField
  only_available: boolean
  page: number
}

export interface CatalogSearchResult {
  items: CatalogBook[]
  total: number
  page: number
  page_size: number
}

export async function searchCatalog(params: CatalogSearchParams, signal?: AbortSignal): Promise<CatalogSearchResult> {
  const { data } = await apiClient.get<ApiEnvelope<CatalogSearchResult>>('/books', { params, signal })
  return data.data
}
