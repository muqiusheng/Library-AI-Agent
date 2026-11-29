import { apiClient, type ApiEnvelope } from './client'
import type { BorrowingOverview } from '@/types/borrowing'

export async function getBorrowing(): Promise<BorrowingOverview> {
  const response = await apiClient.get<ApiEnvelope<BorrowingOverview>>('/borrowing')
  return response.data.data
}
