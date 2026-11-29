import { apiClient, type ApiEnvelope } from './client'
import type { BorrowingRecord, ReaderBinding } from '@/types/borrowing'

export interface BorrowingReader {
  user_id: string
  student_no: string
  display_name: string | null
  binding: ReaderBinding | null
}
export interface ManagedLoan extends BorrowingRecord {
  user_id: string
  student_no: string
  display_name: string | null
}
export interface LoansPage { items: ManagedLoan[]; total: number; page: number; page_size: number }
export interface BorrowingStats {
  as_of: string
  borrowed_count: number
  borrower_count: number
  current_count: number
  overdue_count: number
  returned_count: number
}
export interface LoanCreate {
  user_id: string
  title: string
  author: string | null
  barcode: string
  borrowed_on: string
  due_on: string
  collection_location: string | null
}
const base = '/admin/borrowing'
export async function findBorrowingReaders(query: string) {
  return (await apiClient.get<ApiEnvelope<BorrowingReader[]>>(`${base}/readers`, { params: { query } })).data.data
}
export async function saveReaderBinding(userId: string, readerId: string) {
  return (await apiClient.put<ApiEnvelope<ReaderBinding>>(`${base}/readers/${userId}/binding`, { reader_id: readerId })).data.data
}
export async function listLoans(params: { query: string; state: string; page: number }) {
  return (await apiClient.get<ApiEnvelope<LoansPage>>(`${base}/loans`, { params })).data.data
}
export async function createLoan(payload: LoanCreate) {
  return (await apiClient.post<ApiEnvelope<ManagedLoan>>(`${base}/loans`, payload)).data.data
}
export async function recordReturn(id: string, returnedOn: string) {
  return (await apiClient.post<ApiEnvelope<ManagedLoan>>(`${base}/loans/${id}/return`, { returned_on: returnedOn })).data.data
}
export async function recordRenewal(id: string, dueOn: string) {
  return (await apiClient.post<ApiEnvelope<ManagedLoan>>(`${base}/loans/${id}/renew`, { due_on: dueOn })).data.data
}
export async function getBorrowingStats(fromDate: string, toDate: string) {
  return (await apiClient.get<ApiEnvelope<BorrowingStats>>(`${base}/stats`, {
    params: { from_date: fromDate || undefined, to_date: toDate || undefined },
  })).data.data
}
