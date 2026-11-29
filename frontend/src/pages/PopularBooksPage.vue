<template>
  <main class="min-h-dvh bg-paper px-5 py-6 sm:px-8 lg:px-12">
    <div class="mx-auto max-w-[1200px]">
      <RouterLink class="mb-7 inline-flex min-h-11 items-center gap-2 rounded-lg text-sm font-medium text-navy underline-offset-4 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-4" to="/workspace">
        <svg class="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7" d="m10 5-7 7 7 7M3 12h18" /></svg>
        返回工作台
      </RouterLink>
      <InterestBookList />
    </div>
  </main>
</template>
<script setup lang="ts">
import InterestBookList from '@/components/recommendation/InterestBookList.vue'
</script>
