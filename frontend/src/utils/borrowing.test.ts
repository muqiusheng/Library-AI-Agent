import { describe, expect, it } from 'vitest'
import type { BorrowingRecord } from '@/types/borrowing'
import { libraryDate, loanStatus, remainingDays, reminderRecords, renewalDueDate, selectBorrowingRecords } from './borrowing'

const asOf = '2026-11-29'
function record(id: string, dueOn: string, extra: Partial<BorrowingRecord> = {}): BorrowingRecord {
  return { id, title: 'Python 程序设计', author: '测试作者', barcode: id,
    borrowed_on: '2026-11-01', due_on: dueOn, returned_on: null,
    collection_location: '总馆', renewal_count: 0, ...extra }
}
const records = [
  record('later', '2026-12-07'),
  record('returned', '2026-11-28', { returned_on: '2026-11-27' }),
  record('overdue', '2026-11-28'),
  record('boundary', '2026-12-06'),
  record('today', asOf),
]

describe('borrowing categories and calendar days', () => {
  it('reminds about overdue loans, today and exactly seven days, including already renewed books', () => {
    const loans = [...records, record('renewed', '2026-12-01', { renewal_count: 1 })]
    expect(reminderRecords({ records: loans, as_of: asOf, due_soon_days: 7 }).map(r => r.id))
      .toEqual(['overdue', 'today', 'renewed', 'boundary'])
  })

  it('extends the original due date before expiry and today after expiry, across years', () => {
    expect(renewalDueDate('2026-12-07', '2026-11-30')).toBe('2027-01-06')
    expect(renewalDueDate('2026-11-30', '2026-11-30')).toBe('2026-12-30')
    expect(renewalDueDate('2026-10-01', '2026-11-30')).toBe('2026-12-30')
  })

  it('uses the Shanghai calendar day for the daily reminder even in another browser time zone', () => {
    expect(libraryDate(new Date('2026-11-30T15:59:59Z'))).toBe('2026-11-30')
    expect(libraryDate(new Date('2026-11-30T16:00:00Z'))).toBe('2026-12-01')
  })
  it('includes today and the last reminder day, excluding overdue and returned books', () => {
    expect(selectBorrowingRecords(records, 'due', asOf, 7).map(r => r.id)).toEqual(['today', 'boundary'])
    expect(selectBorrowingRecords(records, 'current', asOf, 7).map(r => r.id)).toEqual(['overdue', 'today', 'boundary', 'later'])
  })

  it('keeps returned records in history even when their original due date is past', () => {
    expect(selectBorrowingRecords(records, 'history', asOf, 7).map(r => r.id)).toEqual(['returned'])
    expect(loanStatus(records[1]!, asOf, 7)).toEqual({ label: '已归还', tone: 'returned' })
  })

  it('calculates calendar days across month, year and leap-day boundaries', () => {
    expect(remainingDays('2027-01-01', '2026-12-31')).toBe(1)
    expect(remainingDays('2028-03-01', '2028-02-28')).toBe(2)
    expect(loanStatus(records[2]!, asOf, 7).label).toBe('已逾期 1 天')
    expect(loanStatus(records[4]!, asOf, 7).label).toBe('今日到期')
  })

  it('uses the supplied reminder window rather than a hard-coded library rule', () => {
    expect(selectBorrowingRecords(records, 'due', asOf, 3).map(r => r.id)).toEqual(['today'])
  })

  it('searches title, author and barcode without altering the source order', () => {
    const originalOrder = records.map(r => r.id)
    expect(selectBorrowingRecords(records, 'current', asOf, 7, ' python   测试作者 ').length).toBe(4)
    expect(selectBorrowingRecords(records, 'current', asOf, 7, 'BOUNDARY').map(r => r.id)).toEqual(['boundary'])
    expect(records.map(r => r.id)).toEqual(originalOrder)
  })

  it('filters history by inclusive borrowing dates and sorts by return date', () => {
    const history = [
      record('first', '2026-12-01', { borrowed_on: '2026-10-01', returned_on: '2026-11-01' }),
      record('second', '2026-12-01', { borrowed_on: '2026-11-01', returned_on: '2026-11-28' }),
    ]
    expect(selectBorrowingRecords(history, 'history', asOf, 7).map(r => r.id)).toEqual(['second', 'first'])
    expect(selectBorrowingRecords(history, 'history', asOf, 7, '', '2026-11-01', '2026-11-01').map(r => r.id)).toEqual(['second'])
  })
})
