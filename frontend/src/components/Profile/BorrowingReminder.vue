<template>
  <Teleport to="body">
    <dialog ref="dialog" class="reminder-dialog" aria-labelledby="borrowing-reminder-title" aria-describedby="borrowing-reminder-description" @cancel.prevent="dismiss" @close="opened = false">
      <div class="flex max-h-[85dvh] flex-col">
      <div class="flex shrink-0 items-start justify-between gap-4 border-b border-ink/10 px-5 py-5 sm:px-7">
        <div>
          <h2 id="borrowing-reminder-title" class="text-xl font-semibold text-navy">逾期提醒</h2>
          <p class="mt-1 text-xs text-ink/60">借阅到期与续借</p>
        </div>
        <button type="button" class="close-button" aria-label="关闭逾期提醒" autofocus @click="dismiss">
          <svg class="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path stroke-linecap="round" d="m6 6 12 12M18 6 6 18" /></svg>
        </button>
      </div>

      <div class="min-h-0 overflow-y-auto px-5 py-5 sm:px-7">
        <div id="borrowing-reminder-description" class="text-sm leading-7 text-ink/75">
          <p v-if="upcomingCount">你目前有 <strong class="font-semibold text-navy">{{ upcomingCount }} 本</strong>图书将在 {{ overview?.due_soon_days ?? 7 }} 天内到期（含今天）。</p>
          <p v-if="overdueCount">你有 <strong class="font-semibold text-red-700">{{ overdueCount }} 本</strong>图书已逾期，请及时归还或续借。</p>
          <p v-if="records.length" class="mt-1">每本图书在本次借阅期间可续借一次，延长 30 天。</p>
        </div>
        <p v-if="borrowing.renewalMessage" role="status" class="mt-4 rounded-lg bg-sage/15 p-3 text-sm leading-6 text-navy">{{ borrowing.renewalMessage }}</p>
        <p v-if="borrowing.renewalError" role="alert" class="mt-4 rounded-lg bg-red-50 p-3 text-sm leading-6 text-red-700">{{ borrowing.renewalError }}</p>
        <ul v-if="records.length" class="mt-5 divide-y divide-ink/10 border-y border-ink/10" aria-label="需要关注的借阅图书">
          <li v-for="record in records" :key="record.id" class="flex flex-wrap items-center justify-between gap-3 py-4">
            <div class="min-w-0 flex-1 basis-44">
              <h3 class="break-words text-sm font-medium leading-6 text-navy">{{ record.title }}</h3>
              <p class="mt-1 text-[13px] leading-6 tabular-nums text-ink/65">应还日期 {{ record.due_on }}</p>
              <p class="text-[13px] leading-6" :class="remainingDays(record.due_on, overview!.as_of) < 0 ? 'text-red-700' : 'text-[#85500b]'">{{ loanStatus(record, overview!.as_of, overview!.due_soon_days).label }}</p>
            </div>
            <RenewLoanButton :record="record" />
          </li>
        </ul>
        <p v-else class="py-8 text-center text-sm leading-7 text-ink/70" role="status">近期到期图书已处理完毕。</p>
        <p class="mt-4 text-[13px] leading-6 text-ink/65">未逾期从原应还日延长；已逾期从续借当天延长。已续借的图书请按新的应还日期归还。</p>
      </div>

      <div class="flex shrink-0 flex-wrap justify-end gap-3 border-t border-ink/10 px-5 py-4 sm:px-7">
        <button type="button" class="footer-button" @click="dismiss">稍后处理</button>
        <RouterLink class="footer-button bg-navy text-white hover:bg-navy/90" to="/personal-center/current-loans" @click="dismiss">查看全部借阅</RouterLink>
      </div>
      </div>
    </dialog>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useBorrowingStore } from '@/stores/borrowing'
import { libraryDate, loanStatus, remainingDays, reminderRecords } from '@/utils/borrowing'
import RenewLoanButton from './RenewLoanButton.vue'

const auth = useAuthStore()
const borrowing = useBorrowingStore()
const { overview } = storeToRefs(borrowing)
const route = useRoute()
const dialog = ref<HTMLDialogElement | null>(null)
const opened = ref(false)
const records = computed(() => overview.value ? reminderRecords(overview.value) : [])
const overdueCount = computed(() => records.value.filter(record => remainingDays(record.due_on, overview.value!.as_of) < 0).length)
const upcomingCount = computed(() => records.value.length - overdueCount.value)
let shownKey = ''
let previousOverflow: string | null = null

function dismiss() {
  opened.value = false
  dialog.value?.close()
  restoreScroll()
}

function restoreScroll() {
  if (previousOverflow !== null) {
    document.body.style.overflow = previousOverflow
    previousOverflow = null
  }
}

async function checkReminder() {
  const userId = auth.user?.id
  if (!userId || auth.user?.role !== 'student') return
  if (!overview.value || overview.value.as_of !== libraryDate()) await borrowing.load()
  if (auth.user?.id !== userId || !overview.value || !records.value.length || opened.value) return
  const key = `bookpath_borrowing_reminder:${userId}`
  const day = overview.value.as_of
  if (shownKey === `${key}:${day}`) return
  try { if (localStorage.getItem(key) === day) return } catch { /* The in-memory key still prevents repeats. */ }
  await nextTick()
  if (!dialog.value || auth.user?.id !== userId || opened.value) return
  dialog.value.showModal()
  previousOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  opened.value = true
  shownKey = `${key}:${day}`
  try { localStorage.setItem(key, day) } catch { /* Reminder remains usable when storage is unavailable. */ }
}

watch(() => route.fullPath, () => { void checkReminder() }, { immediate: true })
onBeforeUnmount(() => { dialog.value?.close(); restoreScroll() })
</script>

<style scoped>
.reminder-dialog { @apply m-auto w-[calc(100%_-_2rem)] max-w-2xl overflow-hidden rounded-2xl border-0 bg-white p-0 text-ink shadow-xl; max-height: 85dvh; }
.reminder-dialog::backdrop { background: rgb(15 23 42 / 45%); }
.close-button { @apply inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-ink/60 hover:bg-paper focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-navy; }
.footer-button { @apply inline-flex min-h-11 items-center justify-center rounded-lg px-4 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-navy focus-visible:ring-offset-2; }
</style>
