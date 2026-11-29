export interface BorrowingRecord {
  id: string
  title: string
  author: string | null
  barcode: string | null
  borrowed_on: string
  due_on: string
  returned_on: string | null
  collection_location: string | null
  renewal_count: number
}

export interface BorrowingOverview {
  connection_status: 'connected' | 'not_connected'
  as_of: string
  due_soon_days: number
  synced_at: string | null
  records: BorrowingRecord[]
}

export type BorrowingTab = 'current' | 'due' | 'history'
