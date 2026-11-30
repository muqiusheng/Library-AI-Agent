<template>
  <section aria-labelledby="borrowing-heading">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 id="borrowing-heading" class="text-2xl font-semibold text-navy sm:text-[28px]">{{ pageTitle }}</h1>
        <p class="mt-2 text-sm leading-6 text-ink/65">{{ pageDescription }}</p>
      </div>
      <button class="secondary" :disabled="loading" @click="load">
        <svg class="h-4 w-4" :class="loading && 'animate-spin motion-reduce:animate-none'" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7" d="M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-1l2 3M4 15l2 3a7 7 0 0 0 12-1" /></svg>
        {{ loading ? '正在刷新…' : '刷新记录' }}
      </button>
    </div>

    <aside v-if="!loading && !errorMessage && localMode" class="mt-6 rounded-xl bg-paper px-5 py-4 text-sm leading-6 text-ink/75" aria-label="借阅数据来源">
      <p class="font-medium text-navy">本地借阅记录 · 学校系统尚未接入</p>
      <p class="mt-1">这里展示你自行借阅或管理员登记的本地记录，可直接办理一次本地续借。实际取书、归还及学校系统中的续借请按图书馆流程办理。</p>
      <p class="mt-2 break-all text-xs">{{ overview?.binding ? `学校读者编号：${overview.binding.reader_id} · ${overview.binding.status === 'verified' ? '身份已验证' : '已登记，待学校身份验证'}` : '学校读者编号尚未登记，可联系管理员补充。' }}</p>
    </aside>

    <aside v-if="overview && !loading && !errorMessage && activeTab === 'current' && attentionCount" class="mt-5 rounded-xl border border-amber/30 bg-amber/10 px-5 py-4 text-sm leading-7 text-ink/80" aria-label="借阅到期提醒">
      <p><span v-if="dueSoonCount">{{ dueSoonCount }} 本图书将在 {{ dueSoonDays }} 天内到期（含今天）。</span><span v-if="overdueCount" class="text-red-700">{{ overdueCount }} 本图书已逾期。</span></p>
      <p>每本图书在本次借阅期间可续借一次，延长 30 天；已续借的图书请及时归还。</p>
    </aside>
    <p v-if="borrowing.renewalMessage" role="status" class="mt-5 rounded-lg bg-sage/15 px-5 py-3 text-sm leading-6 text-navy">{{ borrowing.renewalMessage }}</p>
    <p v-if="borrowing.renewalError" role="alert" class="mt-5 rounded-lg bg-red-50 px-5 py-3 text-sm leading-6 text-red-700">{{ borrowing.renewalError }}</p>

    <div class="mt-7 overflow-hidden rounded-2xl border border-ink/10 bg-white">
      <div v-if="loading" role="status" class="space-y-5 p-7" aria-label="正在读取借阅记录">
        <p class="text-sm text-ink/65">正在读取借阅记录…</p>
        <div v-for="i in 3" :key="i" class="h-16 animate-pulse rounded-lg bg-ink/5 motion-reduce:animate-none" aria-hidden="true" />
      </div>

      <div v-else-if="errorMessage" role="alert" class="px-6 py-16 text-center">
        <h2 class="text-lg font-semibold text-navy">借阅记录获取失败</h2>
        <p class="mx-auto mt-3 max-w-md text-sm leading-6 text-ink/65">{{ errorMessage }}</p>
        <button class="secondary mx-auto mt-6" @click="load">重新加载</button>
      </div>

      <div v-else-if="!connected && !localMode" class="flex min-h-[380px] flex-col items-center justify-center px-6 py-16 text-center">
        <div class="mb-5 grid h-16 w-16 place-items-center rounded-2xl bg-paper text-navy/65">
          <svg class="h-8 w-8" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.4" d="M3 5h6a3 3 0 0 1 3 3v13a4 4 0 0 0-4-2H3V5Zm9 3a3 3 0 0 1 3-3h6v14h-5a4 4 0 0 0-4 2M6 9h3m-3 4h3m6-4h3m-3 4h3" /></svg>
        </div>
        <h2 class="text-lg font-semibold text-navy">尚未接入学校借阅系统</h2>
        <p class="mt-3 max-w-md text-sm leading-7 text-ink/65">接入后，你可以在这里查看{{ pageTitle }}记录。<br class="hidden sm:block" />目前请前往学校图书馆系统查询或办理续借。</p>
        <RouterLink class="secondary mt-7" to="/workspace">返回工作台找书</RouterLink>
      </div>

      <template v-else>
        <div class="space-y-4 border-b border-ink/10 p-5 sm:px-6">
          <div class="flex flex-wrap items-center justify-between gap-2 text-sm">
            <p class="text-ink/65">{{ tabDescription }}</p>
            <p v-if="overdueCount && activeTab === 'current'" class="font-medium text-red-700">{{ overdueCount }} 本已逾期，请优先处理</p>
          </div>
          <div class="flex flex-wrap items-end gap-3">
            <label class="w-full min-w-0 sm:w-auto sm:min-w-[240px] sm:flex-1">
              <span class="sr-only">搜索书名、作者或条码号</span>
              <input v-model="search" type="search" class="field" placeholder="搜索书名、作者或条码号" />
            </label>
            <template v-if="activeTab === 'history'">
              <label class="min-w-0 flex-1 text-xs text-ink/65 sm:max-w-[170px]"><span class="mb-1.5 block">借阅日期起</span><input v-model="fromDate" class="field" type="date" :max="toDate || undefined" /></label>
              <label class="min-w-0 flex-1 text-xs text-ink/65 sm:max-w-[170px]"><span class="mb-1.5 block">借阅日期止</span><input v-model="toDate" class="field" type="date" :min="fromDate || undefined" /></label>
            </template>
            <button v-if="hasFilters" class="secondary" @click="clearFilters">清除筛选</button>
          </div>
          <p v-if="invalidDateRange" role="alert" class="text-sm text-red-700">结束日期不能早于开始日期。</p>
        </div>

        <div v-if="!filteredRecords.length" class="px-6 py-20 text-center" role="status">
          <h2 class="text-base font-semibold text-navy">{{ emptyTitle }}</h2>
          <p class="mt-2 text-sm leading-6 text-ink/65">{{ hasFilters ? '试试其他关键词或日期范围。' : emptyDescription }}</p>
          <button v-if="hasFilters" class="secondary mx-auto mt-5" @click="clearFilters">清除筛选</button>
        </div>

        <template v-else>
          <div class="hidden overflow-x-auto md:block" tabindex="0" aria-label="借阅记录表格，可横向滚动">
            <table class="w-full min-w-[760px] text-left text-sm">
              <caption class="sr-only">{{ activeTab === 'history' ? '已归还的借阅历史' : '尚未归还的借阅图书' }}</caption>
              <thead class="bg-paper/60 text-xs font-medium text-ink/65"><tr>
                <th scope="col" class="px-6 py-4">图书信息</th>
                <th scope="col" class="px-4 py-4">借阅日期</th>
                <th scope="col" class="px-4 py-4">{{ activeTab === 'history' ? '归还日期' : '应还日期' }}</th>
                <th scope="col" class="px-4 py-4">状态</th>
                <th scope="col" class="px-6 py-4">馆藏地</th>
                <th v-if="activeTab !== 'history'" scope="col" class="px-6 py-4">续借</th>
              </tr></thead>
              <tbody class="divide-y divide-ink/10">
                <tr v-for="record in paginatedRecords" :key="record.id" class="align-top transition-colors hover:bg-paper/40">
                  <td class="max-w-sm px-6 py-5"><p class="font-medium leading-6 text-navy">{{ record.title }}</p><p class="mt-1 text-xs leading-5 text-ink/65">{{ record.author || '作者信息未提供' }}</p><p v-if="record.barcode" class="mt-1 break-all text-xs tabular-nums text-ink/55">{{ record.barcode.startsWith('local-holding:') ? '本地副本编号' : '条码号' }} {{ record.barcode }}</p></td>
                  <td class="whitespace-nowrap px-4 py-5 tabular-nums text-ink/75">{{ record.borrowed_on }}</td>
                  <td class="whitespace-nowrap px-4 py-5 tabular-nums text-ink/75">{{ activeTab === 'history' ? record.returned_on : record.due_on }}<p v-if="activeTab !== 'history' && record.renewal_count" class="mt-2 text-xs text-ink/60">已续借 {{ record.renewal_count }} 次</p></td>
                  <td class="whitespace-nowrap px-4 py-5"><span class="status-badge" :class="status(record).tone">{{ status(record).label }}</span></td>
                  <td class="max-w-[180px] px-6 py-5 leading-6 text-ink/70">{{ record.collection_location || '未提供' }}</td>
                  <td v-if="activeTab !== 'history'" class="px-6 py-5"><RenewLoanButton :record="record" /></td>
                </tr>
              </tbody>
            </table>
          </div>
          <ul class="divide-y divide-ink/10 md:hidden" aria-label="借阅图书">
            <li v-for="record in paginatedRecords" :key="record.id" class="p-5">
              <div class="flex items-start justify-between gap-3"><h2 class="min-w-0 font-medium leading-6 text-navy">{{ record.title }}</h2><span class="status-badge shrink-0" :class="status(record).tone">{{ status(record).label }}</span></div>
              <p class="mt-1 text-xs leading-5 text-ink/65">{{ record.author || '作者信息未提供' }}</p>
              <dl class="mt-4 grid grid-cols-2 gap-x-4 gap-y-3 text-xs">
                <div><dt class="text-ink/55">借阅日期</dt><dd class="mt-1 tabular-nums text-ink/80">{{ record.borrowed_on }}</dd></div>
                <div><dt class="text-ink/55">{{ activeTab === 'history' ? '归还日期' : '应还日期' }}</dt><dd class="mt-1 tabular-nums text-ink/80">{{ activeTab === 'history' ? record.returned_on : record.due_on }}</dd></div>
                <div class="col-span-2"><dt class="text-ink/55">馆藏地</dt><dd class="mt-1 text-ink/80">{{ record.collection_location || '未提供' }}</dd></div>
                <div v-if="record.barcode" class="col-span-2"><dt class="text-ink/55">{{ record.barcode.startsWith('local-holding:') ? '本地副本编号' : '条码号' }}</dt><dd class="mt-1 break-all tabular-nums text-ink/80">{{ record.barcode }}</dd></div>
                <div v-if="activeTab !== 'history' && record.renewal_count"><dt class="text-ink/55">续借次数</dt><dd class="mt-1 text-ink/80">{{ record.renewal_count }} 次</dd></div>
              </dl>
              <div v-if="activeTab !== 'history'" class="mt-4"><RenewLoanButton :record="record" /></div>
            </li>
          </ul>
          <nav class="flex flex-wrap items-center justify-between gap-3 border-t border-ink/10 px-5 py-4 text-xs text-ink/65 sm:px-6" aria-label="借阅记录分页">
            <p role="status" class="tabular-nums">共 {{ filteredRecords.length }} 条 · 第 {{ page }} / {{ totalPages }} 页</p>
            <div class="flex gap-2"><button class="secondary" :disabled="page <= 1" @click="page--">上一页</button><button class="secondary" :disabled="page >= totalPages" @click="page++">下一页</button></div>
          </nav>
        </template>
      </template>
    </div>
    <p v-if="(connected || localMode) && !loading && !errorMessage" class="mt-4 text-xs leading-6 text-ink/60">{{ localMode ? '本地记录包括学生自行登记和管理员登记，尚未自动同步学校数据。' : '借阅信息以学校图书馆系统为准；续借请前往学校图书馆系统办理。' }}{{ syncedText }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useBorrowingStore } from '@/stores/borrowing'
import type { BorrowingRecord, BorrowingTab } from '@/types/borrowing'
import { loanStatus, remainingDays, reminderRecords, selectBorrowingRecords } from '@/utils/borrowing'
import RenewLoanButton from './RenewLoanButton.vue'

const props = defineProps<{ tab: BorrowingTab }>()
const activeTab = computed(() => props.tab)
const pageTitle = computed(() => activeTab.value === 'history' ? '借阅历史' : activeTab.value === 'due' ? '即将到期' : '当前借阅')
const pageDescription = computed(() => activeTab.value === 'history' ? '查找以往借阅过的图书，查看借阅与归还日期。' : activeTab.value === 'due' ? '查看临近到期的图书，及时安排归还或续借。' : '查看尚未归还的图书及应还日期。')
const borrowing = useBorrowingStore()
const { overview, loading, errorMessage } = storeToRefs(borrowing)
const search = ref('')
const fromDate = ref('')
const toDate = ref('')
const page = ref(1)
const pageSize = 10
const connected = computed(() => overview.value?.connection_status === 'connected')
const localMode = computed(() => overview.value?.data_source === 'local')
const dueSoonDays = computed(() => overview.value?.due_soon_days ?? 7)
const invalidDateRange = computed(() => activeTab.value === 'history' && Boolean(fromDate.value && toDate.value && fromDate.value > toDate.value))
const hasFilters = computed(() => Boolean(search.value || (activeTab.value === 'history' && (fromDate.value || toDate.value))))
const filteredRecords = computed(() => overview.value && !invalidDateRange.value
  ? selectBorrowingRecords(overview.value.records, activeTab.value, overview.value.as_of, dueSoonDays.value, search.value, fromDate.value, toDate.value) : [])
const totalPages = computed(() => Math.max(1, Math.ceil(filteredRecords.value.length / pageSize)))
const paginatedRecords = computed(() => filteredRecords.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const overdueCount = computed(() => overview.value?.records.filter(record => !record.returned_on && remainingDays(record.due_on, overview.value!.as_of) < 0).length ?? 0)
const attentionCount = computed(() => overview.value ? reminderRecords(overview.value).length : 0)
const dueSoonCount = computed(() => attentionCount.value - overdueCount.value)
const tabDescription = computed(() => activeTab.value === 'history' ? '已归还的图书，按归还日期从近到远排列。' : activeTab.value === 'due' ? `未来 ${dueSoonDays.value} 天内到期（含今日），逾期图书请在当前借阅中查看。` : '按应还日期排列，优先展示需要尽快处理的图书。')
const emptyTitle = computed(() => hasFilters.value ? '没有符合条件的借阅记录' : activeTab.value === 'history' ? '暂无借阅历史' : activeTab.value === 'due' ? '暂无即将到期的图书' : '当前没有在借图书')
const emptyDescription = computed(() => activeTab.value === 'history' ? '归还图书后，可以在这里找回借阅记录。' : activeTab.value === 'due' ? `当前没有未来 ${dueSoonDays.value} 天内到期的图书。` : localMode.value ? '在图书详情中选择可借副本并点击“借书”，记录会显示在这里。' : '借阅图书后，记录将在同步后显示在这里。')
const syncedText = computed(() => overview.value?.synced_at ? `最近同步：${new Date(overview.value.synced_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })}` : '')
function status(record: BorrowingRecord) { return loanStatus(record, overview.value!.as_of, dueSoonDays.value) }
function clearFilters() { search.value = ''; fromDate.value = ''; toDate.value = '' }
async function load() {
  page.value = 1
  await borrowing.load()
}
watch([activeTab, search, fromDate, toDate], () => { page.value = 1 })
watch(totalPages, value => { if (page.value > value) page.value = value })
onMounted(load)
</script>

<style scoped>
.secondary { @apply inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-ink/15 bg-white px-3.5 text-sm font-medium text-navy transition-colors hover:bg-paper disabled:cursor-not-allowed disabled:opacity-50; }
.field { @apply min-h-11 w-full min-w-0 rounded-lg border border-ink/20 bg-white px-3 text-sm text-ink placeholder:text-ink/55; }
.status-badge { @apply inline-flex rounded-md px-2 py-1 text-xs font-medium tabular-nums; }
.normal { @apply bg-sage/15 text-navy; }
.due { @apply bg-amber/15 text-[#85500b]; }
.overdue { @apply bg-red-50 text-red-700; }
.returned { @apply bg-ink/5 text-ink/65; }
button:focus-visible, a:focus-visible { @apply outline-none ring-2 ring-navy ring-offset-2; }
</style>
