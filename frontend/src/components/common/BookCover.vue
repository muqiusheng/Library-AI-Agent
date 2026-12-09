<template>
  <div
    v-if="resolvedSrc && !loadFailed"
    class="shrink-0 overflow-hidden border border-black/8 bg-paper"
    :class="sizeClass"
  >
    <img
      :src="resolvedSrc"
      :alt="`${title} 封面`"
      loading="lazy"
      decoding="async"
      class="h-full w-full object-cover"
      @error="loadFailed = true"
    />
  </div>
  <div
    v-else
    class="grid shrink-0 place-items-center bg-gradient-to-br from-navy to-navy-light px-2 text-center font-semibold text-white"
    :class="sizeClass"
  >
    <span class="line-clamp-3 break-words">{{ fallbackText || '馆藏图书' }}</span>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { resolveMediaUrl } from '@/utils/media'

const props = withDefaults(
  defineProps<{
    src?: string | null
    title: string
    fallbackText?: string
    size?: 'sm' | 'md' | 'lg'
  }>(),
  {
    src: null,
    fallbackText: '馆藏图书',
    size: 'md',
  },
)

const sizeClass = computed(
  () =>
    ({
      sm: 'h-20 w-14 rounded-lg text-[10px] leading-4',
      md: 'h-28 w-20 rounded-xl text-xs leading-5',
      lg: 'h-36 w-24 rounded-2xl text-xs leading-5 sm:h-40 sm:w-28',
    })[props.size],
)

const resolvedSrc = computed(() => resolveMediaUrl(props.src))
const loadFailed = ref(false)

watch(
  () => props.src,
  () => {
    loadFailed.value = false
  },
)
</script>
