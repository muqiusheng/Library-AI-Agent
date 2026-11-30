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
  source?: string
  holding_id?: string | null
}

export interface ReaderBinding {
  reader_id: string
  status: 'pending_verification' | 'verified'
}

export interface BorrowResult {
  record: BorrowingRecord
  data_source: 'local' | 'school'
  message: string
}

export interface BorrowingOverview {
  connection_status: 'connected' | 'not_connected'
  as_of: string
  due_soon_days: number
  synced_at: string | null
  records: BorrowingRecord[]
  data_source: 'local' | 'school' | 'none'
  binding: ReaderBinding | null
}

export type BorrowingTab = 'current' | 'due' | 'history'
