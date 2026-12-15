<template>
  <article class="jelly-hover rounded-2xl border border-black/8 bg-white p-4 shadow-sm sm:p-5">
    <div class="flex gap-4">
      <BookCover :src="book.cover_url" :title="book.title" :fallback-text="coverText" size="md" />
      <div class="min-w-0 flex-1">
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0"><h4 class="break-words text-base font-semibold leading-6 text-navy sm:text-lg">{{ book.title }}</h4><p class="mt-1 text-xs text-black/45">{{ book.responsible_person || '责任者未注明' }}<span v-if="book.publication_year"> · {{ book.publication_year }}{{ badge ? ' 年出版' : '' }}</span></p></div>
          <button class="min-h-10 shrink-0 rounded-full bg-amber/15 px-3 py-1.5 text-xs font-medium text-navy focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy" :aria-expanded="showScore" @click="showScore = !showScore">初筛分项</button>
        </div>
        <div class="mt-3 flex flex-wrap gap-1.5"><template v-if="badge">
          <span class="rounded-full bg-navy px-2.5 py-1 text-[11px] text-white" :aria-label="book.exam_subjects?.join('、')">{{ badge }}</span>
          <span v-if="examPurpose" class="rounded-full bg-sage/10 px-2.5 py-1 text-[11px] text-sage">{{ examPurpose }}</span>
        </template><span v-for="topic in book.topics.slice(0, badge ? 0 : 3)" :key="topic" class="rounded-full bg-sage/10 px-2.5 py-1 text-[11px] text-sage">{{ topic }}</span><span class="rounded-full bg-paper px-2.5 py-1 text-[11px] text-black/55">{{ difficultyLabel }}</span><span class="rounded-full bg-paper px-2.5 py-1 text-[11px] text-black/55">{{ book.learning_stage }}</span></div>
        <p v-if="book.content_orientation" class="mt-2 text-xs text-black/50">内容取向 · {{ contentOrientationLabel(book.content_orientation) }}</p>
        <p class="mt-3 line-clamp-3 text-sm leading-6 text-black/60">{{ book.reason }}</p>
      </div>
    </div>
    <p v-if="interest.statuses[book.book_id]" class="mt-3 text-xs text-black/45">{{ interest.statuses[book.book_id].heat_count ? `近30天有 ${interest.statuses[book.book_id].heat_count} 人标记想读` : '近30天暂无人标记想读' }}</p>
    <MatchBreakdown v-if="showScore" class="mt-4" :scores="book.scores" :total="book.total_score" />
    <div class="mt-4 flex flex-wrap gap-2"><button v-for="item in feedbackOptions" :key="item.type" class="feedback transition-colors" :class="selectedFeedback === item.type && 'feedback-active'" type="button" @click="feedback(item.type)">{{ item.label }}</button></div>
    <div class="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-black/5 pt-4">
      <p class="text-xs text-black/45"><strong class="text-sage">{{ book.available_count }}</strong> 本可借 · {{ book.holdings_count }} 个馆藏副本</p>
      <div class="flex flex-wrap gap-2">
        <WantReadButton :book-id="book.book_id" />
        <ReadingProgressSelect :book-id="book.book_id" />
        <button class="jelly-hover min-h-10 rounded-xl border border-black/10 px-3 text-xs font-medium text-navy" @click="$emit('detail', book)">查看详情</button><button class="jelly-hover min-h-10 rounded-xl bg-navy px-3 text-xs font-medium text-white" @click="$emit('add-to-path', book)">加入路径</button>
      </div>
    </div>
    <p v-if="notice" class="mt-2 text-right text-xs text-sage" role="status">{{ notice }}</p>
  </article>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { contentOrientationLabel } from '@/utils/contentOrientation'
import { sendFeedback, type FeedbackType } from '@/api/engagement'
import type { RecommendationCardData } from '@/types/recommendation'
import BookCover from '@/components/common/BookCover.vue'
import MatchBreakdown from './MatchBreakdown.vue'
import WantReadButton from './WantReadButton.vue'
import ReadingProgressSelect from './ReadingProgressSelect.vue'
import { useReadingInterestStore } from '@/stores/readingInterest'

const props = defineProps<{ book: RecommendationCardData; setId: string }>()
defineEmits<{ detail: [book: RecommendationCardData]; 'add-to-path': [book: RecommendationCardData] }>()
const showScore = ref(false)
const interest = useReadingInterestStore()
const selectedFeedback = ref<FeedbackType | null>(null); const notice = ref('')
const feedbackOptions: { type: FeedbackType; label: string }[] = [{ type: 'like', label: '喜欢' }, { type: 'not_interested', label: '不感兴趣' }, { type: 'too_hard', label: '太难' }, { type: 'too_easy', label: '太简单' }]
const examPurpose = computed(() => props.book.purpose_tags?.find(tag => ['考研基础', '考研专项'].includes(tag)))
const badge = computed(() => {
  const names: Record<string, string> = { '408-数据结构': '数据结构', '408-计算机组成原理': '计组', '408-操作系统': '操作系统', '408-计算机网络': '计网' }
  const subjects = [...new Set(props.book.exam_subjects)].filter(s => names[s])
  if (!subjects.length) return ''
  if (subjects.length === 4) return '408全科'
  return '408·' + names[subjects[0]] + (subjects.length > 1 ? ' +' + (subjects.length - 1) : '')
})
const coverText = computed(() => props.book.topics[0] || '馆藏图书')
const difficultyLabel = computed(() => ({ beginner: '入门', intermediate: '中阶', advanced: '进阶', unknown: '未标注' }[props.book.difficulty] || props.book.difficulty))

async function feedback(type: FeedbackType) {
  if (selectedFeedback.value === type) {
    selectedFeedback.value = null
    notice.value = ''
    return
  }
  selectedFeedback.value = type
  notice.value = '反馈已用于下一轮推荐'
  // Optimistic UI update: run network request in background without blocking
  sendFeedback(props.setId, props.book.book_id, type).catch(() => {
    notice.value = '反馈提交失败，请重试'
    selectedFeedback.value = null
  })
}
</script>

<style scoped>
.feedback { @apply rounded-full border border-black/10 px-2.5 py-1.5 text-[11px] text-black/45; }
.feedback-active { @apply border-sage bg-sage/10 text-sage; }
</style>
