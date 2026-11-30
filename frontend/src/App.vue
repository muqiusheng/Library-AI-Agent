<template>
    <router-view />
    <BorrowingReminder v-if="auth.isAuthenticated && auth.user?.role === 'student'" />
</template>

<script setup lang="ts">
import { useThemeStore } from '@/stores/theme'
import { useAuthStore } from '@/stores/auth'
import BorrowingReminder from '@/components/Profile/BorrowingReminder.vue'
const auth = useAuthStore()
useThemeStore()
</script>
