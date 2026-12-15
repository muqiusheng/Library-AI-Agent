<template>
  <Teleport to="body">
    <dialog ref="dialog" class="m-auto w-[calc(100%-2rem)] max-w-2xl rounded-3xl bg-transparent p-0 backdrop:bg-black/35" @cancel.prevent="$emit('close')" @click="backdrop">
      <p v-if="loading" role="status" class="rounded-3xl bg-white p-8 text-navy">正在加载馆藏详情…</p>
      <div v-else-if="error && !detail" class="rounded-3xl bg-white p-8"><p role="alert">{{ error }}</p><button class="mt-4 rounded-xl border px-4 py-2" @click="$emit('close')">关闭</button></div>
      <template v-else-if="detail">
      <div class="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-3xl bg-white p-5 shadow-2xl sm:p-8">
        <header class="flex items-start justify-between gap-4">
          <div class="flex min-w-0 items-start gap-4">
            <BookCover :src="detail.cover_url" :title="detail.title" size="lg" />
            <div class="min-w-0 flex-1">
              <p class="text-xs font-semibold uppercase tracking-[0.16em] text-sage">馆藏详情</p>
              <h2 class="mt-2 break-words text-2xl font-semibold text-navy">{{ detail.title }}</h2>
              <p class="mt-2 text-sm text-black/45">{{ detail.responsible_person || '责任者未注明' }}</p>
            </div>
          </div>
          <button class="jelly-hover grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-black/10 text-xl" aria-label="关闭详情" @click="$emit('close')">×</button>
        </header>
        <div class="mt-5 flex flex-wrap items-center gap-3"><WantReadButton :book-id="detail.book_id" show-heat /><ReadingProgressSelect :book-id="detail.book_id" /></div>
        <p class="mt-4 rounded-xl bg-sage/10 px-4 py-3 text-sm leading-6 text-moss">{{ borrowingSource === 'school' ? '借阅将由学校图书馆系统办理，取书请按图书馆流程进行。' : '当前支持本地借阅登记，尚未同步学校系统。实际取书请按图书馆流程办理。' }}</p>
        <div v-if="borrowResult" role="status" class="mt-3 rounded-xl border border-sage/20 bg-sage/5 p-4 text-sm leading-6 text-navy">
          <p class="font-medium">{{ borrowResult.message }}</p>
          <p class="mt-1 text-xs text-ink/65">借阅日期 {{ borrowResult.record.borrowed_on }} · 应还日期 {{ borrowResult.record.due_on }}</p>
          <RouterLink class="mt-3 inline-flex min-h-11 items-center rounded-lg bg-navy px-4 text-sm font-medium text-white hover:bg-navy-light focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sage" to="/personal-center/current-loans" @click="$emit('close')">查看当前借阅 →</RouterLink>
        </div>
        <p v-if="error" role="alert" class="mt-3 text-sm text-red-700">{{ error }}</p>
        <div class="mt-6 grid grid-cols-2 gap-3 rounded-2xl bg-paper p-4 text-sm"><div><p class="text-xs text-black/40">ISBN</p><p class="mt-1 font-medium">{{ detail.isbn || '未提供' }}</p></div><div><p class="text-xs text-black/40">出版社 / 年份</p><p class="mt-1 font-medium">{{ detail.publisher || '未提供' }} {{ detail.publication_year || '' }}</p></div></div>
        <p class="mt-3 text-sm text-black/55">内容取向 <span class="ml-2 inline-block rounded-full bg-paper px-3 py-1 text-xs text-navy">{{ contentOrientationLabel(detail.content_orientation) }}</span></p>
        <dl v-if="detail.purpose_tags?.length || detail.exam_subjects?.length" class="mt-3 space-y-2 text-sm">
          <div v-if="detail.purpose_tags?.length" class="flex flex-wrap gap-2">
            <dt class="text-black/55">用途</dt><dd class="break-words text-navy">{{ detail.purpose_tags.join('、') }}</dd>
          </div>
          <div v-if="detail.exam_subjects?.length" class="flex flex-wrap gap-2">
            <dt class="text-black/55">考研科目</dt><dd class="break-words text-navy">{{ detail.exam_subjects.join('、') }}</dd>
          </div>
        </dl>
        <p v-if="editionNotice" role="note" class="mt-3 rounded-xl bg-paper p-3 text-sm leading-6 text-navy">{{ editionNotice }}</p>
        <p v-if="detail.description" class="mt-6 text-sm leading-7 text-black/60">{{ detail.description }}</p>
        <section v-if="tocLines.length" class="mt-6 rounded-2xl border border-black/8 bg-paper/70 p-4">
          <button
            type="button"
            class="flex min-h-10 w-full items-center justify-between gap-3 text-left text-sm font-semibold text-navy focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-navy"
            :aria-expanded="tocExpanded"
            @click="tocExpanded = !tocExpanded"
          >
            <span>图书目录 <span class="ml-1.5 text-xs font-normal text-black/45">共 {{ tocLines.length }} 行</span></span>
            <span class="shrink-0 text-xs font-medium text-sage">{{ tocExpanded ? '收起' : '展开查看' }}</span>
          </button>
          <div v-if="tocExpanded" class="mt-3 max-h-72 overflow-y-auto border-t border-black/8 pt-3 text-xs leading-6 text-ink/75 whitespace-pre-wrap">{{ detail.toc }}</div>
        </section>
        <MatchBreakdown class="mt-6" v-if="book?.scores && book.total_score !== undefined" :scores="book.scores" :total="book.total_score" />
        <section class="mt-7">
          <h3 class="font-semibold text-navy">馆藏副本（{{ detail.holdings_count }}）</h3>
          <p class="mt-2 text-xs leading-5 text-ink/60">选择一个可借副本进行登记；“模拟预约”仍为独立的演示操作。</p>
          <div class="mt-3 space-y-3">
            <article v-for="holding in detail.holdings" :key="holding.id" class="rounded-2xl border border-black/8 p-4 text-sm">
              <div class="flex items-center justify-between gap-2">
                <strong class="text-navy">{{ holding.collection_location || '馆藏地未注明' }}</strong>
                <span class="rounded-full px-2 py-1 text-xs" :class="borrowedLoans[holding.id] || holding.book_status !== 'available' ? 'bg-amber/15 text-navy' : 'bg-sage/10 text-moss'">{{ borrowedLoans[holding.id] ? '你已借阅' : holding.book_status === 'available' ? '在馆' : holding.book_status }}</span>
              </div>
              <dl class="mt-3 grid grid-cols-2 gap-3 text-xs">
                <div><dt class="text-black/40">所在地</dt><dd class="mt-1">{{ holding.current_location || '—' }}</dd></div>
                <div><dt class="text-black/40">排架号</dt><dd class="mt-1">{{ holding.shelf_number || '—' }}</dd></div>
                <div class="col-span-2"><dt class="text-black/40">索书号</dt><dd class="mt-1 font-medium">{{ holding.call_number || '—' }}</dd></div>
              </dl>
              <div v-if="holding.book_status === 'available' && holding.circulation_status === 'lendable'" class="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-black/5 pt-3">
                <span class="text-xs text-moss">{{ borrowedLoans[holding.id] ? `应还日期 ${borrowedLoans[holding.id]!.due_on}` : reservationNotice[holding.id] }}</span>
                <div class="ml-auto flex flex-wrap gap-2">
                  <button class="min-h-11 rounded-xl border border-ink/15 px-3 text-xs font-medium text-navy hover:bg-paper disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sage" :disabled="reserving === holding.id || Boolean(reservationNotice[holding.id]) || Boolean(borrowedLoans[holding.id])" @click="reserve(holding.id)">{{ reserving === holding.id ? '预约中…' : reservationNotice[holding.id] ? '已模拟预约' : '模拟预约' }}</button>
                  <button v-if="auth.user?.role === 'student'" class="min-h-11 rounded-xl bg-navy px-5 text-sm font-semibold text-white transition-colors hover:bg-navy-light disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sage" :disabled="Boolean(borrowing) || Boolean(borrowedLoans[holding.id])" @click="borrow(holding.id)">{{ borrowing === holding.id ? '借阅登记中…' : borrowedLoans[holding.id] ? '已借阅' : '借书' }}</button>
                </div>
              </div>
              <p v-if="borrowErrors[holding.id]" role="alert" class="mt-3 text-sm leading-6 text-red-700">{{ borrowErrors[holding.id] }}</p>
              <RouterLink v-if="borrowedLoans[holding.id]" class="mt-2 inline-flex min-h-11 items-center text-xs font-medium text-moss underline underline-offset-4" to="/personal-center/current-loans" @click="$emit('close')">在当前借阅中查看</RouterLink>
            </article>
          </div>
        </section>
      </div>
      </template>
    </dialog>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { contentOrientationLabel } from '@/utils/contentOrientation'
import { splitTocLines } from '@/utils/media'
import { createReservation } from '@/api/notifications'
import { borrowBook, getBorrowing } from '@/api/borrowing'
import { getCatalogDetail, type CatalogDetail } from '@/api/readingInterest'
import { useAuthStore } from '@/stores/auth'
import { useReadingInterestStore } from '@/stores/readingInterest'
import type { BorrowingRecord, BorrowResult } from '@/types/borrowing'
import type { RecommendationCardData } from '@/types/recommendation'
import { getApiErrorMessage } from '@/utils/apiError'
import BookCover from '@/components/common/BookCover.vue'
import MatchBreakdown from './MatchBreakdown.vue'
import WantReadButton from './WantReadButton.vue'
import ReadingProgressSelect from './ReadingProgressSelect.vue'

const props = defineProps<{ book: (Pick<RecommendationCardData, 'book_id' | 'title'> & Partial<RecommendationCardData>) | null }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const detail = ref<CatalogDetail | null>(null), loading = ref(false), error = ref('')
const tocExpanded = ref(false)
const editionNotice = computed(() => {
  if (!detail.value?.purpose_tags?.includes('考研专项')) return ''
  const year = detail.value.exam_year
  const target = props.book?.target_exam_year
  if (!year || !target) return '请核对资料版次，并对照目标年度考试大纲复习。'
  return year < target ? `此书题名标示 ${year} 年，复习时请对照 ${target} 年考试大纲。` : ''
})
const tocLines = computed(() => splitTocLines(detail.value?.toc))
const interest = useReadingInterestStore()
const auth = useAuthStore()
const borrowing = ref<string | null>(null)
const borrowResult = ref<BorrowResult | null>(null)
const borrowingSource = ref<'local' | 'school' | 'none'>('none')
const borrowedLoans = reactive<Record<string, BorrowingRecord>>({})
const borrowErrors = reactive<Record<string, string>>({})
watch(() => props.book?.book_id, async (id) => {
  detail.value = null; error.value = ''; borrowResult.value = null; borrowingSource.value = 'none'; tocExpanded.value = false
  for (const key of Object.keys(borrowedLoans)) delete borrowedLoans[key]
  for (const key of Object.keys(borrowErrors)) delete borrowErrors[key]
  if (!id) { dialog.value?.close(); return }
  loading.value = true
  await nextTick()
  if (!dialog.value?.open) dialog.value?.showModal()
  try {
    const [result, overview] = await Promise.all([
      getCatalogDetail(id),
      auth.user?.role === 'student' ? getBorrowing().catch(() => null) : Promise.resolve(null),
    ])
    if (props.book?.book_id === id) {
      detail.value = result; interest.accept([result])
      borrowingSource.value = overview?.data_source ?? 'none'
      for (const holding of result.holdings) {
        const loan = overview?.records.find(record => !record.returned_on && (record.holding_id === holding.id || record.barcode === `local-holding:${holding.id}`))
        if (loan) borrowedLoans[holding.id] = loan
      }
    }
  } catch { if (props.book?.book_id === id) error.value = '详情加载失败，图书可能已不在当前馆藏中，请稍后重试。' }
  finally { if (props.book?.book_id === id) loading.value = false }
}, { immediate: true })
function backdrop(event: MouseEvent) {
  if (!dialog.value || event.target !== dialog.value) return
  const rect = dialog.value.getBoundingClientRect()
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) emit('close')
}
const reserving = ref<string | null>(null)
const reservationNotice = reactive<Record<string, string>>({})
async function borrow(holdingId: string) {
  if (borrowing.value || borrowedLoans[holdingId]) return
  const bookId = props.book?.book_id
  borrowing.value = holdingId; error.value = ''; borrowResult.value = null
  delete borrowErrors[holdingId]
  try {
    const result = await borrowBook(holdingId)
    if (props.book?.book_id !== bookId) return
    borrowedLoans[holdingId] = result.record; borrowResult.value = result; borrowingSource.value = result.data_source
  } catch (cause) {
    if (props.book?.book_id === bookId) borrowErrors[holdingId] = getApiErrorMessage(cause, '借阅登记失败，请重试。')
  } finally { borrowing.value = null }
}
async function reserve(holdingId: string) {
  reserving.value = holdingId; error.value = ''
  try { await createReservation(holdingId); reservationNotice[holdingId] = '已创建模拟预约'; window.dispatchEvent(new CustomEvent('bookpath:notification-changed')) }
  catch { error.value = '预约未成功，请重试' }
  finally { reserving.value = null }
}
</script>
