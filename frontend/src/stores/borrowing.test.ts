import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import * as api from '@/api/borrowing'
import { useAuthStore } from '@/stores/auth'
import type { BorrowingOverview, BorrowingRecord } from '@/types/borrowing'
import { useBorrowingStore } from './borrowing'

vi.mock('@/api/borrowing', () => ({ getBorrowing: vi.fn(), renewBook: vi.fn() }))
vi.mock('@/stores/auth', async () => {
  const { defineStore } = await import('pinia')
  const { ref } = await import('vue')
  return { useAuthStore: defineStore('test-borrowing-auth', () => ({ user: ref({ id: 'alice' }) })) }
})

function record(id: string): BorrowingRecord {
  return { id, title: `图书 ${id}`, author: null, barcode: id, source: 'local',
    borrowed_on: '2026-11-01', due_on: '2026-12-01', returned_on: null,
    collection_location: null, renewal_count: 0 }
}
function overview(): BorrowingOverview {
  return { connection_status: 'not_connected', data_source: 'local', as_of: '2026-11-30',
    due_soon_days: 7, synced_at: null, binding: null, records: [record('a'), record('b')] }
}

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(api.getBorrowing).mockResolvedValue(overview())
})

describe('shared borrowing and renewal state', () => {
  it('shares the initial request between the global reminder and the borrowing page', async () => {
    const store = useBorrowingStore()
    await Promise.all([store.load(), store.load()])
    expect(api.getBorrowing).toHaveBeenCalledTimes(1)
    expect(store.overview?.records).toHaveLength(2)
  })

  it('updates the renewed book immediately, leaves other books eligible, and ignores duplicate clicks', async () => {
    const store = useBorrowingStore()
    await store.load()
    const original = store.overview!.records[0]!
    let resolve!: (value: Awaited<ReturnType<typeof api.renewBook>>) => void
    vi.mocked(api.renewBook).mockImplementation(() => new Promise(done => { resolve = done }))
    const request = store.renew(original)
    expect(store.renewingIds.has('a')).toBe(true)
    await store.renew(original)
    expect(api.renewBook).toHaveBeenCalledTimes(1)
    resolve({ record: { ...original, due_on: '2026-12-31', renewal_count: 1 }, data_source: 'local', message: '续借成功' })
    await request
    expect(store.overview!.records[0]!.due_on).toBe('2026-12-31')
    expect(store.overview!.records[0]!.renewal_count).toBe(1)
    expect(store.overview!.records[1]!.renewal_count).toBe(0)
    expect(store.renewingIds.size).toBe(0)
    await store.renew(store.overview!.records[0]!)
    expect(api.renewBook).toHaveBeenCalledTimes(1)
  })

  it('preserves the original due date on failure and allows retry', async () => {
    const store = useBorrowingStore()
    await store.load()
    vi.mocked(api.renewBook).mockRejectedValueOnce(new Error('network'))
    await store.renew(store.overview!.records[0]!)
    expect(store.renewalError).toBeTruthy()
    expect(store.overview!.records[0]!.due_on).toBe('2026-12-01')
    expect(store.renewingIds.size).toBe(0)
  })

  it('clears reader data on an account switch and discards a late response from the previous reader', async () => {
    const auth = useAuthStore()
    const store = useBorrowingStore()
    let resolve!: (value: BorrowingOverview) => void
    vi.mocked(api.getBorrowing).mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const request = store.load()
    auth.user = { ...auth.user!, id: 'bob' }
    resolve(overview())
    await request
    expect(store.overview).toBeNull()
    expect(store.loading).toBe(false)
  })
})
