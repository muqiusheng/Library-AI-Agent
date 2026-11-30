<template>
  <button
    type="button"
    class="renew-button"
    :disabled="used || busy || !local"
    :aria-label="`${record.title}：${label}`"
    :title="used ? '本次借阅的续借机会已使用' : local ? '每条借阅记录可续借一次，延长 30 天' : '请前往学校图书馆系统办理续借'"
    @click="borrowing.renew(record)"
  >{{ label }}</button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useBorrowingStore } from '@/stores/borrowing'
import type { BorrowingRecord } from '@/types/borrowing'

const props = defineProps<{ record: BorrowingRecord }>()
const borrowing = useBorrowingStore()
const used = computed(() => props.record.renewal_count >= 1)
const busy = computed(() => borrowing.renewingIds.has(props.record.id))
const local = computed(() => props.record.source === 'local')
const label = computed(() => busy.value ? '正在续借…' : used.value ? '已续借' : local.value ? '续借 30 天' : '学校系统办理')
</script>

<style scoped>
.renew-button { @apply inline-flex min-h-11 shrink-0 items-center justify-center rounded-lg border border-ink/15 bg-white px-3.5 text-sm font-medium text-navy transition-colors hover:bg-paper focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-navy focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:bg-ink/5 disabled:text-ink/50; }
</style>
