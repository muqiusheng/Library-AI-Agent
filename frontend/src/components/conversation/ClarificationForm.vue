<template>
  <section class="max-w-2xl rounded-2xl border border-sage/20 bg-paper/60 p-4 sm:p-6" aria-label="补充选书需求">
    <template v-if="active">
      <div class="mb-5">
        <p class="text-base font-semibold text-ink">补充选书需求</p>
        <p class="mt-1 whitespace-pre-wrap text-sm leading-6 text-ink/65">{{ form.intro }}</p>
        <p :id="`${form.id}-hint`" class="mt-2 text-xs leading-5 text-sage">按你的情况填写，不确定的可以留空。也可以继续在聊天中补充。</p>
      </div>
      <form :aria-describedby="`${form.id}-hint`" @submit.prevent="submit(false)">
        <fieldset :disabled="busy" class="min-w-0 space-y-5 disabled:opacity-60">
          <div v-for="question in form.questions" :key="question.id">
            <label :for="`${form.id}-${question.id}`" class="clarification-label">{{ question.label }}</label>
            <textarea
              :id="`${form.id}-${question.id}`"
              v-model="answers[question.id]"
              :placeholder="question.placeholder"
              :aria-describedby="`${form.id}-hint`"
              class="clarification-input"
              rows="2"
              maxlength="700"
            />
          </div>
          <div>
            <label :for="`${form.id}-notes`" class="clarification-label">其他补充 <span class="font-normal text-ink/45">（选填）</span></label>
            <textarea :id="`${form.id}-notes`" v-model="notes" class="clarification-input" rows="2" maxlength="700" placeholder="还有哪些希望选书时考虑的情况？" />
          </div>
          <div class="flex flex-wrap items-center gap-3 border-t border-sage/15 pt-4">
            <button type="submit" class="clarification-button bg-navy text-white hover:bg-navy-light">{{ busy ? '正在处理…' : '提交回答' }}</button>
            <button v-if="form.can_recommend" type="button" class="clarification-button border border-sage/25 text-navy hover:bg-sage/10" @click="submit(true)">直接推荐</button>
          </div>
        </fieldset>
      </form>
    </template>
    <details v-else class="text-sm text-ink/60">
      <summary class="cursor-pointer py-1 font-medium focus-visible:outline focus-visible:outline-2 focus-visible:outline-navy">此前的选书问题</summary>
      <ul class="mt-3 space-y-2 pl-4"><li v-for="question in form.questions" :key="question.id" class="list-disc leading-6">{{ question.label }}</li></ul>
      <p class="mt-3 text-xs text-sage">这份问题已结束，可在聊天中继续补充或修改需求。</p>
    </details>
  </section>
</template>

<script setup lang="ts">
import { reactive, ref } from 'vue'
import type { ClarificationFormData, ClarificationSubmission } from '@/types/conversation'

const props = defineProps<{ form: ClarificationFormData; active: boolean; busy: boolean }>()
const emit = defineEmits<{ submit: [submission: ClarificationSubmission] }>()
const answers = reactive<Record<string, string>>({})
const notes = ref('')

function submit(direct: boolean) {
  if (!props.active || props.busy) return
  emit('submit', {
    form_id: props.form.id,
    answers: Object.fromEntries(props.form.questions.map(item => [item.id, answers[item.id]?.trim() ?? ''])),
    additional_notes: notes.value.trim(),
    direct
  })
}
</script>

<style scoped>
.clarification-label {
  @apply mb-2 block text-sm font-medium leading-6 text-ink;
}
.clarification-input {
  @apply block w-full resize-y rounded-xl border border-sage/25 bg-white/80 px-3 py-3 text-sm leading-6 text-ink placeholder:text-ink/40 focus:border-navy focus:outline-none focus:ring-2 focus:ring-navy/15 disabled:cursor-wait;
  min-height: 88px;
}
.clarification-button {
  @apply min-h-11 rounded-xl px-4 py-2 text-sm font-medium focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-navy disabled:cursor-wait;
}
</style>
