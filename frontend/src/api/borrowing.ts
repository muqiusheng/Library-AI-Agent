import { apiClient, type ApiEnvelope } from './client'
import type { BorrowingOverview, BorrowResult } from '@/types/borrowing'

export async function getBorrowing(): Promise<BorrowingOverview> {
  const response = await apiClient.get<ApiEnvelope<BorrowingOverview>>('/borrowing')
  return response.data.data
}

export async function borrowBook(holdingId: string): Promise<BorrowResult> {
  const response = await apiClient.post<ApiEnvelope<BorrowResult>>('/borrowing', { holding_id: holdingId })
  return response.data.data
}

export async function renewBook(loanId: string): Promise<BorrowResult> {
  const response = await apiClient.post<ApiEnvelope<BorrowResult>>(`/borrowing/${loanId}/renew`)
  return response.data.data
}
