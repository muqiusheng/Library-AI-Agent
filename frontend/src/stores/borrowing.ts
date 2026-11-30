import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

import { getBorrowing, renewBook } from '@/api/borrowing'
import { useAuthStore } from '@/stores/auth'
import type { BorrowingOverview, BorrowingRecord } from '@/types/borrowing'
import { getApiErrorMessage } from '@/utils/apiError'

export const useBorrowingStore = defineStore('borrowing', () => {
  const auth = useAuthStore()
  const overview = ref<BorrowingOverview | null>(null)
  const loading = ref(false)
  const errorMessage = ref('')
  const renewalMessage = ref('')
  const renewalError = ref('')
  const renewingIds = ref<Set<string>>(new Set())
  let pendingLoad: Promise<void> | null = null
  let generation = 0

  watch(() => auth.user?.id, () => {
    generation++
    overview.value = null
    loading.value = false
    errorMessage.value = ''
    renewalMessage.value = ''
    renewalError.value = ''
    renewingIds.value = new Set()
    pendingLoad = null
  }, { flush: 'sync' })

  function load(): Promise<void> {
    if (pendingLoad) return pendingLoad
    const currentGeneration = generation
    loading.value = true
    errorMessage.value = ''
    pendingLoad = (async () => {
      try {
        const result = await getBorrowing()
        if (currentGeneration === generation) overview.value = result
      } catch (error) {
        if (currentGeneration === generation) {
          overview.value = null
          errorMessage.value = getApiErrorMessage(error, '暂时无法获取借阅记录，请稍后重新加载。')
        }
      } finally {
        if (currentGeneration === generation) {
          loading.value = false
          pendingLoad = null
        }
      }
    })()
    return pendingLoad
  }

  async function renew(record: BorrowingRecord): Promise<void> {
    if (record.returned_on || record.renewal_count >= 1 || renewingIds.value.has(record.id)) return
    const currentGeneration = generation
    renewingIds.value.add(record.id)
    renewalMessage.value = ''
    renewalError.value = ''
    try {
      const result = await renewBook(record.id)
      if (currentGeneration !== generation) return
      if (overview.value) {
        overview.value.records = overview.value.records.map(item => item.id === record.id ? result.record : item)
      }
      renewalMessage.value = result.message
    } catch (error) {
      if (currentGeneration === generation) {
        renewalError.value = getApiErrorMessage(error, '续借失败，请稍后重试。')
      }
    } finally {
      if (currentGeneration === generation) renewingIds.value.delete(record.id)
    }
  }

  return { overview, loading, errorMessage, renewalMessage, renewalError, renewingIds, load, renew }
})
