<template>
  <main class="personal-center flex h-dvh w-full overflow-hidden bg-paper" @keydown.esc="mobileMenuOpen = false">
    <div v-if="mobileMenuOpen" class="fixed inset-0 z-30 bg-black/35 lg:hidden" @click="mobileMenuOpen = false" />
    
    <!-- Left Sidebar -->
    <aside id="personal-navigation" class="fixed inset-y-0 left-0 z-40 flex w-[248px] shrink-0 flex-col bg-navy px-5 py-6 text-white transition-[transform,margin] duration-200 motion-reduce:transition-none lg:static" :class="[desktopSidebarOpen ? 'lg:translate-x-0 lg:ml-0' : 'lg:-translate-x-full lg:-ml-[248px]', mobileMenuOpen ? 'translate-x-0' : '-translate-x-full']" :inert="(!mobileMenuOpen && !isDesktop) || (!desktopSidebarOpen && isDesktop)">
      <div class="flex items-start justify-between">
        <div>
          <p class="text-xs font-semibold uppercase tracking-[0.22em] text-amber">BookPath AI</p>
          <h1 class="mt-2 text-2xl font-semibold">个人中心</h1>
        </div>
        <button class="grid h-10 w-10 place-items-center rounded-lg hover:bg-white/10 lg:hidden" aria-label="关闭导航" @click="mobileMenuOpen = false"><svg class="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-width="1.7" d="m6 6 12 12M18 6 6 18" /></svg></button>
      </div>
      
      <nav aria-label="个人中心导航" class="mt-9 flex min-h-0 flex-1 flex-col gap-7 overflow-y-auto pb-5 text-sm">
        <section v-for="group in navigation" :key="group.label" :aria-label="group.label" :class="group.label === '账号与设置' ? 'mt-auto pt-4' : ''">
          <h2 class="mb-2 px-3 text-xs font-medium tracking-wider text-white/60">{{ group.label }}</h2>
          <div class="space-y-1">
            <RouterLink v-for="item in group.items" :key="item.to" :to="item.to"
              class="flex min-h-11 items-center gap-3 rounded-lg px-3 text-white/75 transition-colors hover:bg-white/10 hover:text-white"
              active-class="!bg-white/15 !text-white font-semibold">
              <svg class="h-5 w-5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path :d="item.icon" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.6" /></svg>
              {{ item.label }}
            </RouterLink>
          </div>
        </section>
      </nav>
      
      <div class="mt-3 border-t border-white/10 pt-4">
        <RouterLink class="flex min-h-11 w-full items-center justify-center rounded-lg border border-white/30 text-sm font-medium transition-colors hover:bg-white/10" to="/workspace">返回工作台</RouterLink>
      </div>
    </aside>

    <!-- Right Content Area -->
    <section class="flex min-w-0 flex-1 flex-col overflow-y-auto bg-paper">
      <header class="flex min-h-[76px] items-center gap-4 border-b border-ink/10 px-5 py-4 sm:px-8">
        <button class="grid h-10 w-10 shrink-0 place-items-center rounded-lg border border-ink/15 text-ink/70 hover:bg-ink/5 lg:hidden" aria-label="打开个人中心导航" aria-controls="personal-navigation" :aria-expanded="mobileMenuOpen" @click="mobileMenuOpen = true"><svg class="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"><path stroke-linecap="round" stroke-width="1.7" d="M4 6h16M4 12h16M4 18h10" /></svg></button>
        <button class="hidden h-10 w-10 shrink-0 place-items-center rounded-lg border border-ink/15 text-ink/70 hover:bg-ink/5 lg:grid" :aria-label="desktopSidebarOpen ? '收起导航' : '展开导航'" aria-controls="personal-navigation" :aria-expanded="desktopSidebarOpen" @click="desktopSidebarOpen = !desktopSidebarOpen">
          <svg class="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h7" />
          </svg>
        </button>
        <p class="min-w-0 truncate text-sm text-ink/65">{{ currentGroup }}<span class="mx-3 text-ink/30" aria-hidden="true">/</span><span class="font-medium text-navy">{{ currentLabel }}</span></p>
      </header>
        <div class="flex-1 p-5 sm:p-8 lg:p-10">
          <div class="mx-auto w-full max-w-[1200px]"><RouterView /></div>
        </div>
      </section>
  </main>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()
const mobileMenuOpen = ref(false)
const desktopSidebarOpen = ref(true)
const desktopMedia = window.matchMedia('(min-width: 1024px)')
const isDesktop = ref(desktopMedia.matches)
function updateDesktop(event: MediaQueryListEvent) { isDesktop.value = event.matches }
onMounted(() => desktopMedia.addEventListener('change', updateDesktop))
onUnmounted(() => desktopMedia.removeEventListener('change', updateDesktop))

const navigation = [
  { label: '借阅服务', items: [
    { label: '当前借阅', to: '/personal-center/current-loans', icon: 'M4 4h6a3 3 0 0 1 3 3v14a4 4 0 0 0-4-2H4V4Zm9 3a3 3 0 0 1 3-3h4v15h-3a4 4 0 0 0-4 2' },
    { label: '即将到期', to: '/personal-center/due-soon', icon: 'M12 8v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z' },
    { label: '借阅历史', to: '/personal-center/borrowing-history', icon: 'M3 4v5h5M3 9a9 9 0 1 1 0 6m9-8v5l3 2' },
  ] },
  { label: '阅读与学习', items: [
    { label: '我的想读', to: '/personal-center/wanted', icon: 'M6 3h12v18l-6-4-6 4V3Z' },
    { label: '学习路径', to: '/personal-center/paths', icon: 'M9 4a2 2 0 1 0 4 0 2 2 0 0 0-4 0ZM3 20a2 2 0 1 0 4 0 2 2 0 0 0-4 0Zm14 0a2 2 0 1 0 4 0 2 2 0 0 0-4 0ZM11 6v5M5 18v-3a4 4 0 0 1 4-4h6a4 4 0 0 1 4 4v3' },
    { label: '阅读偏好', to: '/personal-center/profile', icon: 'M4 7h4m4 0h8M4 17h8m4 0h4M8 4v6m8 4v6' },
  ] },
  { label: '账号与设置', items: [
    { label: '个人资料', to: '/personal-center/basic', icon: 'M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a8 8 0 0 1 16 0v2' },
    { label: '设置', to: '/personal-center/theme', icon: 'M4 7h9m4 0h3M4 17h3m4 0h9M13 4v6M7 14v6' },
  ] },
]
const currentGroup = computed(() => navigation.find(group => group.items.some(item => route.path.startsWith(item.to)))?.label ?? '个人中心')
const currentLabel = computed(() => navigation.flatMap(group => group.items).find(item => route.path.startsWith(item.to))?.label ?? '个人中心')

// Close mobile menu on route change
watch(() => route.fullPath, () => {
  mobileMenuOpen.value = false
})
</script>

<style scoped>
.personal-center :deep(:focus-visible) { outline: 2px solid rgb(var(--color-amber)); outline-offset: 3px; }
</style>
