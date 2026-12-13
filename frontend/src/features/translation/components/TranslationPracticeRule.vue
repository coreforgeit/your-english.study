<script setup lang="ts">
import { ChevronLeft, ChevronRight, Lightbulb } from '@lucide/vue';
import Dialog from 'primevue/dialog';
import { computed, ref, watch } from 'vue';

import type { TranslationText } from '@/features/translation/api/translationApi';
import { formatPracticeHint } from '@/features/translation/formatPracticeHint';

const props = defineProps<{
  practiceError: TranslationText['practice_error'];
  isLoading: boolean;
}>();

const showHints = ref(false);
const hintIndex = ref(0);
const hints = computed(() => [...(props.practiceError?.hints ?? [])].sort(
  (left, right) => left.order - right.order || left.id - right.id,
));
const currentHint = computed(() => hints.value[hintIndex.value] ?? null);
const hintHtml = computed(() => formatPracticeHint(currentHint.value?.hint ?? ''));

function openHints() {
  if (props.isLoading || !hints.value.length) return;
  hintIndex.value = 0;
  showHints.value = true;
}

function changeHint(offset: number) {
  hintIndex.value = Math.max(0, Math.min(hints.value.length - 1, hintIndex.value + offset));
}

watch(() => [props.practiceError, props.isLoading], () => {
  showHints.value = false;
  hintIndex.value = 0;
});
</script>

<template>
  <section class="practice-rule" aria-labelledby="translation-practice-rule-label">
    <div class="practice-rule-heading" aria-live="polite">
      <span id="translation-practice-rule-label" class="practice-rule-label">Отрабатываем</span>
      <strong>{{ isLoading ? 'Выбираем правило…' : practiceError?.name ?? 'Общая практика перевода' }}</strong>
    </div>
    <button
      type="button" class="practice-rule-help"
      aria-label="Подсказки к правилу" title="Подсказки к правилу"
      aria-haspopup="dialog" :aria-expanded="showHints"
      :disabled="isLoading || !hints.length" @click="openHints"
    >
      <Lightbulb :size="22" aria-hidden="true" />
    </button>
  </section>

  <Dialog
    v-model:visible="showHints" modal dismissable-mask
    :header="practiceError?.name ?? 'Подсказки к правилу'"
    :style="{ width: 'min(420px, calc(100vw - 24px))' }"
    :block-scroll="true" :draggable="false"
    :close-button-props="{ 'aria-label': 'Закрыть подсказки' }"
  >
    <p v-if="practiceError" class="practice-rule-description">Тренируем: {{ practiceError.description }}.</p>
    <article v-if="currentHint" class="practice-hint-card" aria-live="polite" aria-atomic="true">
      <div class="practice-hint-content" v-html="hintHtml" />
    </article>
    <nav class="practice-hint-navigation" aria-label="Карточки подсказок">
      <button
        type="button" class="practice-hint-page" aria-label="Предыдущая подсказка"
        :disabled="hintIndex === 0" @click="changeHint(-1)"
      >
        <ChevronLeft :size="22" aria-hidden="true" />
      </button>
      <span role="status">{{ hints.length ? hintIndex + 1 : 0 }} из {{ hints.length }}</span>
      <button
        type="button" class="practice-hint-page" aria-label="Следующая подсказка"
        :disabled="hintIndex >= hints.length - 1" @click="changeHint(1)"
      >
        <ChevronRight :size="22" aria-hidden="true" />
      </button>
    </nav>
  </Dialog>
</template>

<style scoped>
.practice-rule {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: 16px;
  background: var(--color-surface);
}
.practice-rule-heading {
  display: grid;
  flex: 1;
  gap: 4px;
  min-width: 0;
  color: var(--color-text);
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.practice-rule-label {
  color: var(--color-text-muted);
  font-size: 12px;
}
.practice-rule-help, .practice-hint-page {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  padding: 8px;
  border: 2px solid var(--color-transparent);
  border-radius: 12px;
  background: var(--color-primary-soft);
  color: var(--color-primary-text);
  cursor: pointer;
}
.practice-rule-help:focus-visible, .practice-hint-page:focus-visible {
  border-color: var(--color-accent);
}
button:disabled {
  opacity: 0.5;
  cursor: default;
}
.practice-rule-description {
  margin: 0 0 16px;
  color: var(--color-text-muted);
  font-size: 14px;
  line-height: 1.5;
}
.practice-hint-card {
  min-height: 180px;
  padding: 16px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-surface);
  color: var(--color-text);
  font-size: 16px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.practice-hint-content :deep(strong) {
  display: inline-block;
  margin-bottom: 8px;
}
.practice-hint-content :deep(em) {
  color: var(--color-primary-text);
}
.practice-hint-navigation {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 16px;
  color: var(--color-text-muted);
  font-size: 14px;
}
</style>
