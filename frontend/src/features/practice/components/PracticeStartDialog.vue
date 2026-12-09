<script setup lang="ts">
import { computed } from 'vue';
import StartDialog from '@/shared/components/StartDialog.vue';
import type { PracticeMode } from '@/shared/practice';

const props = defineProps<{ mode: PracticeMode }>();
const emit = defineEmits<{ start: [] }>();
const isLearn = computed(() => props.mode === 'learn');
</script>

<template>
  <StartDialog
    :id="mode"
    :title="isLearn ? 'Начнём учить?' : 'Пора повторить?'"
    :description="isLearn ? 'Новые слова будут сохранены в ваш словарь.' : 'Повторение помогает закрепить слова в памяти.'"
    :button-label="isLearn ? 'Выучить новое слово' : 'Начать повторение'"
    @start="emit('start')"
  />
</template>
