<template>
  <section class="space-y-5" aria-labelledby="loan-management-title">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 id="loan-management-title" class="text-xl font-semibold text-slate-800">借阅登记与查询</h2>
        <p class="mt-1 text-sm leading-6 text-slate-500">维护读者的借还记录，查看在借情况与到期日期。</p>
      </div>
      <span class="rounded-md bg-amber/15 px-3 py-2 text-xs font-medium text-slate-700">本地记录 · 学校系统未接入</span>
    </div>
    <p class="text-sm leading-6 text-slate-500">此处操作仅更新本地记录。每条借阅记录可续借一次，延长 30 天；实际借还及学校系统中的续借仍须按图书馆流程办理。</p>
    <p v-if="message" role="status" class="rounded-lg bg-emerald-50 p-4 text-sm text-emerald-700">{{ message }}</p>
    <p v-if="errorMessage" role="alert" class="rounded-lg bg-red-50 p-4 text-sm text-red-700">{{ errorMessage }}</p>

    <article class="panel">
      <div class="panel-head flex-wrap">
        <h3 class="font-semibold text-slate-800">借阅概况</h3>
        <form class="flex flex-wrap items-end gap-2" @submit.prevent="loadStats">
          <label class="text-xs text-slate-500">借出日期起<input v-model="fromDate" class="field mt-1" type="date" :max="toDate || undefined" /></label>
          <label class="text-xs text-slate-500">借出日期止<input v-model="toDate" class="field mt-1" type="date" :min="fromDate || undefined" /></label>
          <button class="secondary" :disabled="statsLoading">{{ statsLoading ? '查询中…' : '查询统计' }}</button>
        </form>
      </div>
      <p v-if="statsError" role="alert" class="px-5 pt-4 text-sm text-red-700">{{ statsError }}</p>
      <dl v-if="stats" class="grid grid-cols-2 gap-6 p-5 lg:grid-cols-5" :aria-busy="statsLoading">
        <div v-for="metric in metrics" :key="metric.label"><dt class="text-xs text-slate-500">{{ metric.label }}</dt><dd class="mt-2 text-2xl font-semibold tabular-nums" :class="metric.urgent ? 'text-red-700' : 'text-slate-800'">{{ metric.value }}</dd></div>
      </dl>
      <p v-else class="p-5 text-sm text-slate-500" role="status">{{ statsLoading ? '正在读取统计…' : '统计暂不可用，请重新查询。' }}</p>
      <p class="px-5 pb-4 text-xs leading-6 text-slate-500">借出、借阅人数与已归还按所选借出日期统计；当前在借和逾期统计全部本地记录。续借不增加借出次数。</p>
    </article>

    <details class="panel" :open="formOpen" @toggle="formOpen = ($event.target as HTMLDetailsElement).open">
      <summary class="cursor-pointer px-5 py-4 font-semibold text-slate-800">登记本地借阅 / 维护读者编号</summary>
      <div class="space-y-5 border-t border-slate-100 p-5">
        <form class="flex flex-wrap items-end gap-3" @submit.prevent="searchReaders">
          <label class="min-w-0 flex-1 text-sm text-slate-600">查找读者<input v-model="readerQuery" class="field mt-2" placeholder="输入学号或姓名" maxlength="100" required /></label>
          <button class="secondary" :disabled="readerLoading || busy">{{ readerLoading ? '查找中…' : '查找读者' }}</button>
        </form>
        <ul v-if="readers.length" class="grid gap-2 sm:grid-cols-2" aria-label="查找到的读者，最多显示 20 位">
          <li v-for="reader in readers" :key="reader.user_id"><button type="button" class="reader-option" :aria-pressed="selectedReader?.user_id === reader.user_id" :disabled="busy" @click="selectReader(reader)">{{ reader.display_name || '未设置姓名' }} <span class="ml-2 font-normal text-slate-500">{{ reader.student_no }}</span></button></li>
        </ul>
        <p v-else-if="readerSearched" role="status" class="text-sm text-slate-500">未找到可用读者，请核对学号或姓名。</p>
        <template v-if="selectedReader">
          <p class="rounded-lg bg-slate-50 px-4 py-3 text-sm text-slate-700">当前读者：<strong>{{ selectedReader.display_name || selectedReader.student_no }}</strong> · {{ selectedReader.student_no }}</p>
          <form class="flex flex-wrap items-end gap-3" @submit.prevent="saveBinding">
            <label class="min-w-0 flex-1 text-sm text-slate-600">学校读者编号<input v-model="readerId" class="field mt-2" maxlength="128" required placeholder="尚未登记，可选填写" /></label>
            <button class="secondary" :disabled="busy">保存编号</button>
            <p class="w-full text-xs text-slate-500">{{ selectedReader.binding?.status === 'verified' ? '当前编号已验证；修改后需重新验证。' : '此处仅登记编号，不代表已完成学校身份验证，也不会触发学校数据查询。' }}</p>
          </form>
          <form class="grid gap-4 border-t border-slate-100 pt-5 sm:grid-cols-2" @submit.prevent="submitLoan">
            <label class="form-label">书名<input v-model="form.title" class="field mt-2" required maxlength="500" /></label>
            <label class="form-label">实体书条码号<input v-model="form.barcode" class="field mt-2" required maxlength="128" placeholder="同一本实体书的唯一条码" /></label>
            <label class="form-label">作者（选填）<input v-model="form.author" class="field mt-2" maxlength="255" /></label>
            <label class="form-label">馆藏地（选填）<input v-model="form.collection_location" class="field mt-2" maxlength="255" /></label>
            <label class="form-label">借阅日期<input v-model="form.borrowed_on" class="field mt-2" type="date" :max="today" required /></label>
            <label class="form-label">应还日期<input v-model="form.due_on" class="field mt-2" type="date" :min="form.borrowed_on" required /></label>
            <div class="sm:col-span-2"><button class="primary" :disabled="busy">{{ busy ? '正在保存…' : '保存本地借阅' }}</button></div>
          </form>
        </template>
      </div>
    </details>

    <article class="panel">
      <form class="panel-head flex-wrap" @submit.prevent="searchLoans">
        <label class="w-full min-w-0 sm:w-auto sm:flex-1"><span class="sr-only">搜索借阅记录</span><input v-model="query" class="field" maxlength="100" placeholder="搜索学号、姓名、书名或条码号" /></label>
        <label><span class="sr-only">借阅状态</span><select v-model="state" class="field"><option value="all">全部状态</option><option value="current">当前在借</option><option value="overdue">已逾期</option><option value="returned">已归还</option></select></label>
        <button class="secondary" :disabled="loading || busy">{{ loading ? '查询中…' : '查询记录' }}</button>
      </form>
      <p v-if="listError" role="alert" class="p-5 text-sm text-red-700">{{ listError }} <button class="font-medium underline" @click="loadLoans">重试</button></p>
      <p v-else-if="loading" class="p-8 text-center text-sm text-slate-500" role="status">正在读取借阅记录…</p>
      <p v-else-if="!loans.items.length" class="p-10 text-center text-sm text-slate-500" role="status">暂无符合条件的本地记录。可在上方登记借阅，或调整查询条件。</p>
      <div v-else class="overflow-x-auto" tabindex="0" aria-label="本地借阅表格，可横向滚动">
        <table class="w-full min-w-[850px] text-left text-sm">
          <caption class="sr-only">本地借阅记录</caption>
          <thead class="bg-slate-50 text-xs text-slate-500"><tr><th scope="col">读者</th><th scope="col">图书 / 条码</th><th scope="col">借阅日期</th><th scope="col">应还日期</th><th scope="col">状态</th><th scope="col">本地登记</th></tr></thead>
          <tbody class="divide-y divide-slate-100"><tr v-for="loan in loans.items" :key="loan.id" class="align-top hover:bg-slate-50">
            <td><p class="font-medium text-slate-800">{{ loan.display_name || '未设置姓名' }}</p><p class="mt-1 text-xs text-slate-500">{{ loan.student_no }}</p></td>
            <td class="max-w-xs"><p class="font-medium text-slate-800">{{ loan.title }}</p><p class="mt-1 break-all text-xs tabular-nums text-slate-500">{{ loan.barcode }}</p></td>
            <td class="whitespace-nowrap tabular-nums">{{ loan.borrowed_on }}</td>
            <td class="whitespace-nowrap tabular-nums">{{ loan.due_on }}<p class="mt-1 text-xs text-slate-500">续借 {{ loan.renewal_count }} 次</p></td>
            <td class="whitespace-nowrap"><span :class="loanStatus(loan, today, 7).tone === 'overdue' ? 'text-red-700' : 'text-slate-600'">{{ loanStatus(loan, today, 7).label }}</span><p v-if="loan.returned_on" class="mt-1 text-xs tabular-nums text-slate-500">{{ loan.returned_on }}</p></td>
            <td><div v-if="!loan.returned_on" class="flex gap-3 whitespace-nowrap"><button class="action" :disabled="busy" @click="startAction(loan, 'return')">登记归还</button><button class="action" :disabled="busy || loan.renewal_count >= 1" @click="startAction(loan, 'renew')">{{ loan.renewal_count >= 1 ? '已续借' : '续借 30 天' }}</button></div><span v-else class="text-xs text-slate-500">已完成</span></td>
          </tr></tbody>
        </table>
      </div>
      <form v-if="actionLoan" class="space-y-3 border-t border-slate-100 bg-slate-50 p-5" @submit.prevent="submitAction">
        <p class="text-sm font-medium text-slate-800">{{ actionKind === 'return' ? '登记归还' : '登记续借' }}：{{ actionLoan.title }} · {{ actionLoan.student_no }}</p>
        <p v-if="actionKind === 'renew'" class="text-sm leading-6 text-slate-500">未逾期从原应还日延长 30 天；已逾期从今天延长 30 天。</p>
        <div class="flex flex-wrap items-end gap-3"><label class="form-label">{{ actionKind === 'return' ? '实际归还日期' : '新的应还日期' }}<input ref="actionDateInput" v-model="actionDate" class="field mt-2" type="date" required :readonly="actionKind === 'renew'" :min="actionKind === 'return' ? actionLoan.borrowed_on : undefined" :max="actionKind === 'return' ? today : undefined" /></label><button class="primary" :disabled="busy">保存登记</button><button type="button" class="secondary" :disabled="busy" @click="actionLoan = null">取消</button></div>
      </form>
      <nav class="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 px-5 py-4 text-xs text-slate-500" aria-label="管理端借阅分页"><p class="tabular-nums">共 {{ loans.total }} 条 · 第 {{ page }} / {{ totalPages }} 页</p><div class="flex gap-2"><button class="secondary" :disabled="page <= 1 || loading || busy" @click="changePage(-1)">上一页</button><button class="secondary" :disabled="page >= totalPages || loading || busy" @click="changePage(1)">下一页</button></div></nav>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { createLoan, findBorrowingReaders, getBorrowingStats, listLoans, recordRenewal, recordReturn, saveReaderBinding, type BorrowingReader, type BorrowingStats, type LoansPage, type ManagedLoan } from '@/api/adminBorrowing'
import { getApiErrorMessage } from '@/utils/apiError'
import { loanStatus, renewalDueDate } from '@/utils/borrowing'

const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
const query = ref(''), state = ref('all'), page = ref(1)
const appliedQuery = ref(''), appliedState = ref('all')
const loans = ref<LoansPage>({ items: [], total: 0, page: 1, page_size: 20 })
const stats = ref<BorrowingStats | null>(null), fromDate = ref(''), toDate = ref('')
const loading = ref(false), statsLoading = ref(false), busy = ref(false), readerLoading = ref(false)
const message = ref(''), errorMessage = ref(''), listError = ref(''), statsError = ref('')
const formOpen = ref(false), readerQuery = ref(''), readerId = ref(''), readerSearched = ref(false)
const readers = ref<BorrowingReader[]>([]), selectedReader = ref<BorrowingReader | null>(null)
const form = reactive({ title: '', barcode: '', author: '', collection_location: '', borrowed_on: today, due_on: '' })
const actionLoan = ref<ManagedLoan | null>(null), actionKind = ref<'return' | 'renew'>('return'), actionDate = ref('')
const actionDateInput = ref<HTMLInputElement | null>(null)
const totalPages = computed(() => Math.max(1, Math.ceil(loans.value.total / loans.value.page_size)))
const metrics = computed(() => [
  { label: '期间借出次数', value: stats.value?.borrowed_count ?? 0 },
  { label: '期间借阅人数', value: stats.value?.borrower_count ?? 0 },
  { label: '期间借出中已归还', value: stats.value?.returned_count ?? 0 },
  { label: '当前在借 · 全部', value: stats.value?.current_count ?? 0 },
  { label: '当前逾期 · 全部', value: stats.value?.overdue_count ?? 0, urgent: (stats.value?.overdue_count ?? 0) > 0 },
])
async function loadLoans() {
  loading.value = true; listError.value = ''
  try { loans.value = await listLoans({ query: appliedQuery.value, state: appliedState.value, page: page.value }) }
  catch (error) { listError.value = getApiErrorMessage(error, '借阅记录读取失败，请重试。') }
  finally { loading.value = false }
}
async function loadStats() {
  statsLoading.value = true; statsError.value = ''
  try { stats.value = await getBorrowingStats(fromDate.value, toDate.value) }
  catch (error) { stats.value = null; statsError.value = getApiErrorMessage(error, '借阅统计读取失败，请重试。') }
  finally { statsLoading.value = false }
}
function searchLoans() { appliedQuery.value = query.value.trim(); appliedState.value = state.value; page.value = 1; actionLoan.value = null; void loadLoans() }
function changePage(direction: number) { page.value += direction; actionLoan.value = null; void loadLoans() }
async function searchReaders() {
  readerLoading.value = true; readerSearched.value = false; errorMessage.value = ''; readers.value = []
  try { readers.value = await findBorrowingReaders(readerQuery.value.trim()); readerSearched.value = true }
  catch (error) { errorMessage.value = getApiErrorMessage(error, '读者查询失败。') }
  finally { readerLoading.value = false }
}
function selectReader(reader: BorrowingReader) { selectedReader.value = reader; readerId.value = reader.binding?.reader_id ?? ''; message.value = ''; errorMessage.value = '' }
async function saveBinding() {
  if (!selectedReader.value || busy.value) return
  busy.value = true; message.value = ''; errorMessage.value = ''
  try { selectedReader.value.binding = await saveReaderBinding(selectedReader.value.user_id, readerId.value.trim()); message.value = '读者编号已保存，学校身份验证将在真实接口接入后完成。' }
  catch (error) { errorMessage.value = getApiErrorMessage(error, '读者编号保存失败。') }
  finally { busy.value = false }
}
async function submitLoan() {
  if (!selectedReader.value || busy.value) return
  busy.value = true; message.value = ''; errorMessage.value = ''
  try {
    await createLoan({ ...form, title: form.title.trim(), barcode: form.barcode.trim(), author: form.author.trim() || null, collection_location: form.collection_location.trim() || null, user_id: selectedReader.value.user_id })
    message.value = '本地借阅已登记，读者可在个人中心查看。'
    form.title = ''; form.barcode = ''; form.author = ''; form.collection_location = ''; form.due_on = ''
    page.value = 1; await Promise.all([loadLoans(), loadStats()])
  } catch (error) { errorMessage.value = getApiErrorMessage(error, '借阅登记失败。') }
  finally { busy.value = false }
}
async function startAction(loan: ManagedLoan, kind: 'return' | 'renew') {
  actionLoan.value = loan; actionKind.value = kind; actionDate.value = kind === 'return' ? today : renewalDueDate(loan.due_on, today)
  message.value = ''; errorMessage.value = ''; await nextTick(); actionDateInput.value?.focus()
}
async function submitAction() {
  if (!actionLoan.value || busy.value) return
  busy.value = true; message.value = ''; errorMessage.value = ''
  try {
    if (actionKind.value === 'return') await recordReturn(actionLoan.value.id, actionDate.value)
    else await recordRenewal(actionLoan.value.id, actionDate.value)
    message.value = actionKind.value === 'return' ? '本地归还记录已保存。' : '本地续借记录已保存。'
    actionLoan.value = null; page.value = 1; await Promise.all([loadLoans(), loadStats()])
  } catch (error) { errorMessage.value = getApiErrorMessage(error, '登记失败，请重试。') }
  finally { busy.value = false }
}
onMounted(() => { void loadLoans(); void loadStats() })
</script>

<style scoped>
.panel { @apply overflow-hidden rounded-lg border border-slate-200 bg-white; }
.panel-head { @apply flex items-center justify-between gap-3 border-b border-slate-100 px-5 py-4; }
.field { @apply block min-h-11 w-full min-w-0 rounded-md border border-slate-200 bg-slate-50 px-3 text-sm text-slate-800 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100; }
.form-label { @apply min-w-0 text-sm text-slate-600; }
.primary, .secondary { @apply inline-flex min-h-11 items-center justify-center rounded-md px-4 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50; }
.primary { @apply bg-blue-600 text-white hover:bg-blue-700; }
.secondary { @apply border border-slate-200 bg-white text-slate-700 hover:bg-slate-50; }
.reader-option { @apply min-h-11 w-full rounded-md border border-slate-200 px-3 py-2 text-left text-sm font-medium text-slate-700 hover:bg-slate-50; }
.reader-option[aria-pressed="true"] { @apply border-blue-500 bg-blue-50; }
.action { @apply min-h-11 font-medium text-blue-600 hover:underline disabled:opacity-50; }
button:focus-visible, summary:focus-visible { @apply outline-none ring-2 ring-blue-500 ring-offset-2; }
th { @apply px-5 py-3 font-medium; }
td { @apply px-5 py-4; }
</style>
