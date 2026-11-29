import type { BorrowingRecord, BorrowingTab } from '@/types/borrowing'

// Calendar days, independent of the browser's time zone or daylight saving time.
export function remainingDays(dueOn: string, asOf: string): number {
  return Math.round((Date.parse(`${dueOn}T00:00:00Z`) - Date.parse(`${asOf}T00:00:00Z`)) / 86_400_000)
}

export function loanStatus(record: BorrowingRecord, asOf: string, dueSoonDays: number) {
  if (record.returned_on) return { label: '已归还', tone: 'returned' as const }
  const days = remainingDays(record.due_on, asOf)
  if (days < 0) return { label: `已逾期 ${-days} 天`, tone: 'overdue' as const }
  if (days === 0) return { label: '今日到期', tone: 'due' as const }
  if (days <= dueSoonDays) return { label: `还有 ${days} 天到期`, tone: 'due' as const }
  return { label: `剩余 ${days} 天`, tone: 'normal' as const }
}

export function selectBorrowingRecords(
  records: BorrowingRecord[],
  tab: BorrowingTab,
  asOf: string,
  dueSoonDays: number,
  query = '',
  from = '',
  to = '',
): BorrowingRecord[] {
  const terms = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
  return records.filter((record) => {
    if (tab === 'history') {
      if (!record.returned_on) return false
      if (from && record.borrowed_on < from) return false
      if (to && record.borrowed_on > to) return false
    } else {
      if (record.returned_on) return false
      const days = remainingDays(record.due_on, asOf)
      if (tab === 'due' && (days < 0 || days > dueSoonDays)) return false
    }
    const text = [record.title, record.author, record.barcode].filter(Boolean).join(' ').toLocaleLowerCase()
    return terms.every((term) => text.includes(term))
  }).sort((a, b) => tab === 'history'
    ? (b.returned_on ?? '').localeCompare(a.returned_on ?? '') || b.borrowed_on.localeCompare(a.borrowed_on)
    : a.due_on.localeCompare(b.due_on))
}
