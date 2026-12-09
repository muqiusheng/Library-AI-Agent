<template>
  <section ref="pane" aria-label="书目检索" class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-8 sm:px-7 sm:py-12">
    <div class="mx-auto max-w-4xl">
      <p class="text-xs font-medium tracking-widest text-sage">馆藏目录</p>
      <h2 class="mt-3 text-2xl font-semibold tracking-tight text-navy sm:text-3xl">找到你要的那本书</h2>
      <p class="mt-3 text-sm leading-6 text-ink/60">按书名、作者或 ISBN 搜索，查看馆藏位置与可借状态。</p>

      <form role="search" aria-label="检索馆藏" class="mt-8" @submit.prevent="submit()">
        <div class="flex flex-wrap gap-2 rounded-2xl border border-ink/15 bg-ink/5 p-2 focus-within:border-navy/50">
          <label class="flex min-h-11 items-center border-r border-ink/10 pr-2">
            <span class="sr-only">检索字段</span>
            <select v-model="field" class="min-h-11 max-w-28 rounded-lg bg-transparent px-2 text-sm text-navy focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy">
              <option value="all">全部字段</option>
              <option value="title">书名</option>
              <option value="author">作者</option>
              <option value="isbn">ISBN</option>
            </select>
          </label>
          <label class="flex min-w-0 flex-1 items-center">
            <span class="sr-only">书名、作者或 ISBN</span>
            <input ref="searchInput" v-model="keyword" type="search" required maxlength="200" autocomplete="off" :placeholder="placeholders[field]" class="min-h-11 w-full min-w-0 bg-transparent px-2 text-sm text-ink outline-none placeholder:text-ink/40" />
          </label>
          <button type="submit" class="min-h-11 w-full rounded-xl bg-navy px-6 text-sm font-semibold text-paper hover:bg-navy-light focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-navy sm:w-auto">检索</button>
        </div>
        <div class="mt-4 flex flex-wrap items-center justify-between gap-3">
          <label class="flex min-h-8 items-center gap-2 text-sm text-ink/65">
            <input v-model="onlyAvailable" type="checkbox" class="h-4 w-4 accent-navy" @change="filterAvailability" />
            只看在馆可借
          </label>
          <span class="text-xs text-ink/40">检索范围：当前已发布馆藏</span>
        </div>
      </form>

      <div class="mt-8" :aria-busy="loading">
        <div v-if="loading" role="status" class="space-y-4 border-t border-ink/10 py-6">
          <p class="text-sm text-ink/60">正在检索馆藏…</p>
          <div v-for="n in 3" :key="n" aria-hidden="true" class="space-y-3 border-b border-ink/5 py-4 motion-safe:animate-pulse">
            <div class="h-4 w-2/3 rounded bg-ink/10" /><div class="h-3 w-1/3 rounded bg-ink/5" />
          </div>
        </div>
        <div v-else-if="error" role="alert" class="rounded-2xl border border-ink/10 p-6">
          <p class="text-sm text-ink/75">{{ error }}</p>
          <button type="button" class="mt-4 min-h-11 rounded-xl border border-ink/15 px-4 text-sm font-medium text-navy hover:bg-ink/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy" @click="load(true)">重新检索</button>
        </div>
        <template v-else-if="result">
          <div role="status" class="flex flex-wrap items-center justify-between gap-2 border-b border-ink/10 pb-4 text-sm">
            <p class="min-w-0 break-words text-ink/65">“{{ searchedKeyword }}”的检索结果 <span class="ml-1 font-semibold tabular-nums text-navy">{{ result.total }}</span> 条</p>
            <span v-if="result.total" class="text-xs text-ink/40">书名 / ISBN 精确匹配优先</span>
          </div>
          <ul v-if="result.items.length" class="divide-y divide-ink/10">
            <li v-for="book in result.items" :key="book.book_id" class="py-6">
              <article class="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between sm:gap-6">
                <div class="flex min-w-0 flex-1 items-start gap-4">
                  <button type="button" class="shrink-0 rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-navy" :aria-label="`查看《${book.title}》详情`" @click="$emit('detail', book)">
                    <BookCover :src="book.cover_url" :title="book.title" size="sm" />
                  </button>
                  <div class="min-w-0 flex-1">
                    <h3 class="text-lg font-semibold leading-7 text-navy">
                      <button type="button" class="rounded text-left [overflow-wrap:anywhere] hover:underline hover:underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-navy" @click="$emit('detail', book)">{{ book.title }}</button>
                    </h3>
                    <p class="mt-2 break-words text-sm text-ink/70">{{ book.responsible_person || '作者未注明' }}</p>
                    <p class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs leading-5 text-ink/50"><span>{{ book.publisher || '出版社未注明' }}</span><span>{{ book.publication_year ? `${book.publication_year} 年` : '出版年未注明' }}</span></p>
                    <p class="mt-2 break-all text-xs text-ink/40">ISBN {{ book.isbn || '未提供' }}</p>
                  </div>
                </div>
                <div class="flex shrink-0 items-center justify-between gap-4 sm:flex-col sm:items-end sm:gap-3">
                  <p class="text-xs text-ink/55">馆藏 {{ book.holdings_count }} 册 <span class="ml-2 font-medium" :class="book.available_count ? 'text-moss' : 'text-ink/45'">{{ book.available_count ? `可借 ${book.available_count} 册` : '暂无可借副本' }}</span></p>
                  <button type="button" :aria-label="`查看《${book.title}》馆藏详情`" class="min-h-11 rounded-xl border border-ink/15 px-4 text-xs font-medium text-navy hover:border-navy/40 hover:bg-ink/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-navy" @click="$emit('detail', book)">馆藏详情 <span aria-hidden="true" class="ml-1">→</span></button>
                </div>
              </article>
            </li>
          </ul>
          <div v-else class="py-12 text-center">
            <h3 class="text-lg font-semibold text-navy">{{ result.total ? '这一页没有书目' : '没有找到匹配的书目' }}</h3>
            <p class="mt-3 text-sm leading-6 text-ink/55">{{ result.total ? '返回前面的页码继续浏览。' : '试试缩短书名、只输入作者姓氏，或调整可借筛选。' }}</p>
            <button v-if="result.total" type="button" class="mt-5 min-h-11 rounded-xl border border-ink/15 px-4 text-sm text-navy" @click="submit(1)">返回第一页</button>
            <button v-else type="button" class="mt-5 min-h-11 rounded-xl border border-ink/15 px-4 text-sm font-medium text-navy hover:bg-ink/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy" @click="$emit('ask', searchedKeyword)">请 AI馆员帮我找 <span aria-hidden="true">→</span></button>
          </div>
          <nav v-if="result.total > result.page_size" aria-label="检索结果分页" class="flex flex-wrap items-center justify-between gap-3 border-t border-ink/10 py-5">
            <button type="button" :disabled="result.page <= 1" class="min-h-11 rounded-xl border border-ink/15 px-4 text-sm text-navy hover:bg-ink/5 disabled:cursor-not-allowed disabled:opacity-35 focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy" @click="changePage(result.page - 1)">上一页</button>
            <p class="text-xs tabular-nums text-ink/55">第 {{ result.page }} / {{ Math.ceil(result.total / result.page_size) }} 页</p>
            <button type="button" :disabled="result.page * result.page_size >= result.total" class="min-h-11 rounded-xl border border-ink/15 px-4 text-sm text-navy hover:bg-ink/5 disabled:cursor-not-allowed disabled:opacity-35 focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy" @click="changePage(result.page + 1)">下一页</button>
          </nav>
        </template>
        <div v-else class="border-t border-ink/10 py-10">
          <h3 class="text-sm font-medium text-navy">知道书名，直接检索；还没方向，问问馆员。</h3>
          <p class="mt-3 max-w-lg text-sm leading-7 text-ink/55">可以输入完整或部分书名，也可以用作者查找作品。ISBN 支持带连字符的写法。</p>
          <button type="button" class="mt-5 min-h-11 rounded-lg text-sm font-medium text-navy underline decoration-ink/20 underline-offset-4 hover:decoration-navy focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy" @click="$emit('ask', '')">去和 AI馆员聊聊 <span aria-hidden="true">→</span></button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import BookCover from '@/components/common/BookCover.vue'
import { onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { searchCatalog, type CatalogBook, type CatalogSearchField, type CatalogSearchParams, type CatalogSearchResult } from '@/api/catalog'
import { getApiErrorMessage } from '@/utils/apiError'

defineEmits<{ detail: [book: CatalogBook]; ask: [keyword: string] }>()
const route = useRoute()
const router = useRouter()
const pane = ref<HTMLElement | null>(null)
const searchInput = ref<HTMLInputElement | null>(null)
const keyword = ref('')
const field = ref<CatalogSearchField>('all')
const onlyAvailable = ref(false)
const searchedKeyword = ref('')
const loading = ref(false)
const error = ref('')
const result = ref<CatalogSearchResult | null>(null)
const placeholders: Record<CatalogSearchField, string> = {
  all: '输入书名、作者或 ISBN', title: '输入完整或部分书名', author: '输入作者姓名', isbn: '输入 ISBN 编号'
}
let controller: AbortController | undefined
let loadedKey = ''
let pendingKey = ''

function paramsFromRoute(): CatalogSearchParams {
  const value = typeof route.query.field === 'string' ? route.query.field : 'all'
  const page = Number(route.query.page)
  return {
    q: typeof route.query.q === 'string' ? route.query.q.trim().slice(0, 200) : '',
    field: ['all', 'title', 'author', 'isbn'].includes(value) ? value as CatalogSearchField : 'all',
    only_available: route.query.available === '1',
    page: Number.isSafeInteger(page) && page > 0 ? page : 1
  }
}

async function load(force = false) {
  if (route.query.view !== 'search') return
  const params = paramsFromRoute()
  const key = JSON.stringify(params)
  // A mode switch should keep both the results and an unfinished search draft.
  if (!force && (key === loadedKey || key === pendingKey)) return
  controller?.abort()
  pendingKey = ''
  keyword.value = params.q
  field.value = params.field
  onlyAvailable.value = params.only_available
  error.value = ''
  if (!params.q) {
    loadedKey = key
    result.value = null
    loading.value = false
    return
  }
  const request = new AbortController()
  controller = request
  loadedKey = ''
  pendingKey = key
  loading.value = true
  searchedKeyword.value = params.q
  try {
    const response = await searchCatalog(params, request.signal)
    if (request.signal.aborted) return
    result.value = response
    loadedKey = key
  } catch (cause) {
    if (!request.signal.aborted) {
      result.value = null
      error.value = getApiErrorMessage(cause, '检索暂时未成功，请稍后重试')
    }
  } finally {
    if (!request.signal.aborted) {
      pendingKey = ''
      loading.value = false
    }
  }
}

async function navigate(params: CatalogSearchParams) {
  await router.push({ path: '/workspace', query: {
    view: 'search', q: params.q, field: params.field,
    ...(params.only_available ? { available: '1' } : {}),
    ...(params.page > 1 ? { page: String(params.page) } : {})
  } })
}

async function submit(page = 1) {
  if (!keyword.value.trim()) { searchInput.value?.focus(); return }
  const params = { q: keyword.value.trim(), field: field.value, only_available: onlyAvailable.value, page }
  const unchanged = JSON.stringify(params) === JSON.stringify(paramsFromRoute())
  await navigate(params)
  if (unchanged) await load(true)
}

async function changePage(page: number) {
  await navigate({ ...paramsFromRoute(), page })
  pane.value?.scrollTo({ top: 0 })
}

async function filterAvailability() {
  const params = paramsFromRoute()
  if (params.q) await navigate({ ...params, only_available: onlyAvailable.value, page: 1 })
}

watch(() => route.query, () => { void load() }, { immediate: true })
onBeforeUnmount(() => controller?.abort())
</script>
