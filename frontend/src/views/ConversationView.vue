<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import Button from 'primevue/button';

import { useConversation } from '@/features/conversation/composables/useConversation';
import { readAudioLevel } from '@/shared/audio/useAudioRecorder';
import StartDialog from '@/shared/components/StartDialog.vue';

const {
  phase, automatic, error, playbackAnalyser, recordingAnalyser, canReplay,
  replyDetails, transcriptVisible, visibleStarters, canShowMoreStarters, showAnswerStarters,
  isRecording, isStartingRecording, isPaused, start, stop, startRecording, togglePause, send, replay,
} = useConversation();

const analyser = computed(() => playbackAnalyser.value ?? (isPaused.value ? null : recordingAnalyser.value));
const orbScale = ref(1);
const status = computed(() => {
  if (phase.value === 'waiting') return 'Собеседник готовит ответ…';
  if (phase.value === 'playing') return 'Собеседник говорит';
  if (phase.value === 'ready') return 'Начните запись, когда будете готовы';
  if (isPaused.value) return 'Запись на паузе';
  if (isStartingRecording.value) return 'Включаем микрофон…';
  return 'Говорите';
});

watch(analyser, (current, _previous, onCleanup) => {
  orbScale.value = 1;
  if (!current) return;
  const samples = new Uint8Array(current.fftSize);
  const updateOrb = () => {
    orbScale.value = 1 + Math.min(0.28, readAudioLevel(current, samples) * 1.5);
    frame = requestAnimationFrame(updateOrb);
  };
  let frame = requestAnimationFrame(updateOrb);
  onCleanup(() => cancelAnimationFrame(frame));
});
</script>

<template>
  <section class="conversation-layout" aria-label="Разговор">
    <StartDialog
      v-if="phase === 'idle'"
      id="conversation"
      title="Начать разговор"
      :description="error ?? undefined"
      button-label="ОК"
      allow-navigation
      :disabled="isStartingRecording"
      @start="start"
    />

    <template v-else>
      <div class="conversation-visualization">
        <div class="conversation-orb" aria-hidden="true" :style="{ transform: `scale(${orbScale})` }" />
        <p role="status">{{ status }}</p>
      </div>

      <div class="conversation-controls">
        <div v-if="transcriptVisible || visibleStarters.length" class="conversation-details">
          <p v-if="transcriptVisible && replyDetails" class="conversation-transcript" lang="en">{{ replyDetails.text }}</p>
          <ul v-if="visibleStarters.length" aria-label="Варианты начала ответа">
            <li v-for="(starter, index) in visibleStarters" :key="index" lang="en">{{ starter }}</li>
          </ul>
        </div>
        <label class="conversation-mode">
          <input v-model="automatic" type="checkbox" role="switch" />
          Автоматическая отправка
        </label>
        <div class="conversation-actions">
          <Button
            v-if="!automatic && phase === 'ready'"
            label="Начать запись"
            @click="startRecording"
          />
          <template v-else-if="!automatic && phase === 'listening'">
            <Button
              :label="isPaused ? 'Продолжить запись' : 'Приостановить запись'"
              severity="secondary"
              :disabled="!isRecording"
              @click="togglePause"
            />
            <Button label="Отправить" :disabled="!isRecording" @click="send" />
          </template>
          <Button
            label="Повторить"
            aria-label="Повторить последнюю реплику"
            severity="secondary"
            :disabled="!canReplay"
            @click="replay()"
          />
          <Button
            label="Повторить медленно"
            severity="secondary"
            :disabled="!canReplay"
            @click="replay(0.7)"
          />
          <Button
            v-if="replyDetails"
            :label="transcriptVisible ? 'Скрыть текст' : 'Показать текст'"
            severity="secondary"
            :aria-expanded="transcriptVisible"
            @click="transcriptVisible = !transcriptVisible"
          />
          <Button
            v-if="replyDetails?.answerStarters.length"
            label="Помоги ответить"
            severity="secondary"
            :disabled="!canShowMoreStarters"
            @click="showAnswerStarters"
          />
        </div>
        <Button label="Остановить разговор" severity="secondary" @click="stop" />
      </div>
    </template>
  </section>
</template>

<style scoped>
.conversation-layout {
  display: grid;
  grid-template-rows: minmax(220px, 1fr) auto;
  min-height: calc(
    100dvh - var(--app-content-top) - var(--app-content-bottom) - var(--bottom-navigation-height) -
      env(safe-area-inset-top) - env(safe-area-inset-bottom)
  );
  gap: 18px;
}

.conversation-visualization {
  display: grid;
  align-content: center;
  justify-items: center;
  gap: 24px;
  color: var(--color-text-muted);
}

.conversation-orb {
  width: clamp(90px, 28vw, 140px);
  aspect-ratio: 1;
  border-radius: 50%;
  background: radial-gradient(circle at 35% 35%, var(--color-primary-strong), var(--color-accent));
  box-shadow: 0 8px 28px var(--color-shadow-soft);
  transition: transform 90ms ease-out;
}

.conversation-controls,
.conversation-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.conversation-mode {
  display: flex;
  flex-basis: 100%;
  justify-content: center;
  align-items: center;
  gap: 8px;
}

.conversation-details {
  flex-basis: 100%;
  padding: 12px 16px;
  border-radius: 12px;
  background: var(--color-surface);
  overflow-wrap: anywhere;
}

.conversation-details p,
.conversation-details ul {
  margin: 0;
}

.conversation-details ul {
  padding-inline-start: 20px;
  color: var(--color-primary-text);
}

.conversation-transcript + ul {
  margin-top: 8px;
}

@media (prefers-reduced-motion: reduce) {
  .conversation-orb { transform: none !important; }
}
</style>
