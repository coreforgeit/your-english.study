<script setup lang="ts">
import { ArrowRight, Mic, RefreshCw, Send, Square, Trash2 } from '@lucide/vue';
import { computed, ref, watch } from 'vue';
import AudioWaveform from '@/features/practice/components/AudioWaveform.vue';
import TranslationPracticeRule from '@/features/translation/components/TranslationPracticeRule.vue';
import { useTranslationSession } from '@/features/translation/composables/useTranslationSession';
import StartDialog from '@/shared/components/StartDialog.vue';

const {
  showStartDialog, text, answer, recordedAudio, isLoading, isChecking, isBusy, errorMessage,
  isRecording, isStartingRecording, recordingAnalyser,
  localTranscription, isPreparingLocal, isFinishingLocal, liveTranscript, canSubmitRecording,
  generateText, startRecording, finishRecording, stopRecording, deleteRecording, submitRecording,
} = useTranslationSession();

const showRecordingPanel = computed(() => !showStartDialog.value && !!text.value && !answer.value && !isLoading.value);
const recordingPanel = ref<HTMLElement | null>(null);
const recordingPanelHeight = ref(180);

watch(recordingPanel, (panel, _previous, onCleanup) => {
  if (!panel) return;
  const updateHeight = () => { recordingPanelHeight.value = panel.getBoundingClientRect().height; };
  const observer = new ResizeObserver(updateHeight);
  observer.observe(panel);
  updateHeight();
  onCleanup(() => observer.disconnect());
}, { flush: 'post' });
</script>

<template>
  <section
    class="translation-layout"
    :class="{ 'has-recording-panel': showRecordingPanel }"
    :style="{ '--translation-panel-height': `${recordingPanelHeight}px` }"
    aria-label="Перевод текста"
  >
    <StartDialog
      v-if="showStartDialog"
      id="translation"
      title="Начнём переводить?"
      description="Получите текст с подсказками и переведите его голосом."
      button-label="Получить текст для перевода"
      @start="generateText()"
    />
    <header class="translation-heading">
      <h1>Перевод</h1>
      <p>Перевод с русского на английский голосом</p>
    </header>

    <section v-if="!showStartDialog" class="translation-options" aria-label="Настройки перевода">
      <label class="translation-local-toggle">
        <input v-model="localTranscription" type="checkbox" role="switch" :disabled="isBusy" />
        Расшифровка в браузере
      </label>
      <small v-if="localTranscription">
        Расшифровка на устройстве. При первом запуске потребуется загрузить около 35 МБ.
        <a href="https://github.com/dkaraush/tinyasr/tree/39021c5372df3d311c9968583c60331e03ab097b" target="_blank" rel="noopener noreferrer">Исходники TinyASR (GPL)</a>
      </small>
      <small v-else>Расшифровка через API.</small>
    </section>

    <TranslationPracticeRule
      v-if="!showStartDialog" :key="text?.id ?? 'pending'"
      :practice-error="text?.practice_error ?? null" :is-loading="isLoading"
    />

    <div v-if="errorMessage" class="translation-error" role="alert">{{ errorMessage }}</div>
    <div v-if="isLoading" class="translation-status" role="status">
      <span class="answer-check-spinner" aria-hidden="true" />
      <p>Готовим текст для перевода…</p>
    </div>

    <template v-else-if="text">
      <section class="translation-card translation-source" aria-labelledby="translation-source-title">
        <div class="translation-card-heading">
          <h2 id="translation-source-title">Текст <span class="translation-level">{{ text.level }}</span></h2>
          <span class="translation-language">RU</span>
        </div>
        <p class="translation-paragraph" lang="ru">{{ text.text }}</p>
      </section>

      <section v-if="!answer && text.hints.length" class="translation-card" aria-labelledby="translation-hints-title">
        <h2 id="translation-hints-title">Слова и подсказки</h2>
        <div class="translation-table-scroll">
          <table class="translation-hints">
            <thead>
              <tr>
                <th scope="col">English</th>
                <th scope="col">Транскрипция</th>
                <th scope="col">Русский</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(hint, index) in text.hints" :key="index">
                <td lang="en">{{ hint.word }}</td>
                <td class="translation-pronunciation">{{ hint.pronunciation }}</td>
                <td lang="ru">{{ hint.translation }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section v-if="localTranscription && liveTranscript && !answer" class="translation-card">
        <h2>{{ isRecording || isFinishingLocal ? 'Черновик расшифровки' : 'Расшифровка на устройстве' }}</h2>
        <p class="translation-paragraph" lang="en">{{ liveTranscript }}</p>
      </section>

      <div v-if="isChecking" class="translation-status" role="status">
        <span class="answer-check-spinner" aria-hidden="true" />
        <p>Проверяю перевод…</p>
        <small>{{ localTranscription ? 'Разбираем ответ.' : 'Расшифровываем запись и разбираем ответ.' }}</small>
      </div>

      <div v-if="answer" class="translation-results" aria-live="polite">
        <section class="translation-card">
          <h2>Ваш вариант</h2>
          <p class="translation-paragraph" lang="en">{{ answer.transcription }}</p>
        </section>
        <section class="translation-card translation-correct">
          <h2>Правильный вариант</h2>
          <p class="translation-paragraph" lang="en">{{ answer.corrected_text }}</p>
        </section>
        <section class="translation-card">
          <h2>{{ answer.errors.length ? 'Что поправить' : 'Отличная работа!' }}</h2>
          <ol v-if="answer.errors.length" class="translation-corrections">
            <li v-for="(correction, index) in answer.errors" :key="index">
              <div class="translation-correction-fragments">
                <span class="translation-original">{{ correction.original || 'Пропущено' }}</span>
                <ArrowRight :size="16" aria-label="заменить на" />
                <strong class="translation-fixed">{{ correction.corrected || 'Убрать' }}</strong>
              </div>
              <p>{{ correction.comment }}</p>
            </li>
          </ol>
          <p v-else class="translation-paragraph">Ошибок не найдено. Можно переходить к следующему тексту.</p>
        </section>
      </div>
    </template>

    <footer v-if="!showStartDialog" class="translation-actions">
      <section
        v-if="showRecordingPanel"
        ref="recordingPanel"
        class="translation-recording"
        aria-label="Панель записи перевода"
        :aria-busy="isChecking"
      >
        <AudioWaveform :key="isRecording ? 'recording' : 'idle'" :analyser="recordingAnalyser" :is-recording="isRecording" />
        <p class="translation-recording-hint" role="status">
          {{ isRecording
            ? 'Идёт запись · автоотправка после 20 с тишины'
            : isChecking ? 'Проверяем перевод…'
              : isPreparingLocal ? 'Готовим модель распознавания…'
                : isFinishingLocal ? 'Завершаем расшифровку…'
                  : isStartingRecording ? 'Включаем микрофон…'
                    : canSubmitRecording ? 'Ответ готов к отправке'
                      : recordedAudio ? 'Запишите ответ заново или отправьте запись через API' : 'Переведите текст голосом' }}
        </p>
        <div class="translation-recording-controls" role="group" aria-label="Управление записью">
          <button
            type="button" class="translation-button translation-microphone" :disabled="isBusy"
            :aria-label="recordedAudio ? 'Записать перевод заново' : 'Записать перевод'" @click="startRecording"
          >
            <Mic :size="20" /> {{ recordedAudio ? 'Заново' : 'Запись' }}
          </button>
          <button type="button" class="translation-button translation-secondary" :disabled="!isRecording" @click="stopRecording">
            <Square :size="20" /> Стоп
          </button>
          <button
            type="button" class="translation-button translation-primary"
            :disabled="!isRecording && (!canSubmitRecording || isBusy)"
            @click="isRecording ? finishRecording() : submitRecording()"
          >
            <Send :size="20" /> Отправить
          </button>
          <button
            type="button" class="translation-button translation-secondary translation-delete-recording"
            :disabled="!isRecording && (!recordedAudio || isBusy)"
            aria-label="Удалить запись" title="Удалить запись" @click="deleteRecording"
          >
            <Trash2 :size="20" />
          </button>
        </div>
      </section>
      <button type="button" class="translation-button translation-secondary" :disabled="isBusy" @click="generateText()">
        <RefreshCw :size="18" /> {{ text ? 'Создать другой текст' : 'Получить текст' }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.translation-layout {
  display: grid;
  gap: 16px;
  padding-top: 12px;
  padding-bottom: 12px;
}
.translation-layout.has-recording-panel {
  padding-bottom: calc(var(--translation-panel-height) + 12px);
}
.translation-heading {
  padding-right: 44px;
}
.translation-heading h1 {
  margin: 0 0 6px;
  font-size: 26px;
  color: var(--color-text);
}
.translation-heading p {
  margin: 0;
  font-size: 14px;
  color: var(--color-text-muted);
}
.translation-options {
  display: grid;
  gap: 8px;
  color: var(--color-text-muted);
}
.translation-local-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 32px;
  color: var(--color-text);
}
.translation-local-toggle input {
  accent-color: var(--color-accent);
}
.translation-card {
  min-width: 0;
  padding: 20px;
  border: 1px solid var(--color-border);
  border-radius: 16px;
  background: var(--color-surface);
}
.translation-card h2 {
  margin: 0 0 16px;
  font-size: 17px;
  line-height: 1.4;
}
.translation-card-heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.translation-level {
  display: inline-block;
  margin-left: 6px;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--color-primary-soft);
  color: var(--color-primary-text);
  font-size: 12px;
  vertical-align: middle;
}
.translation-language {
  color: var(--color-text-muted);
  font-size: 11px;
  font-weight: 800;
}
.translation-paragraph {
  margin: 0;
  font-size: 16px;
  line-height: 1.75;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.translation-table-scroll {
  overflow-x: auto;
}
.translation-hints {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  text-align: left;
  font-size: 13px;
  line-height: 1.5;
}
.translation-hints th {
  padding: 0 6px 10px;
  color: var(--color-text-muted);
  font-size: 11px;
}
.translation-hints td {
  padding: 10px 6px;
  border-top: 1px solid var(--color-border);
  vertical-align: top;
  overflow-wrap: anywhere;
}
.translation-hints td:first-child {
  color: var(--color-primary-text);
  font-weight: 700;
}
.translation-pronunciation {
  color: var(--color-text-muted);
}
.translation-results, .translation-actions, .translation-recording {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.translation-recording {
  position: fixed;
  z-index: 25;
  bottom: calc(var(--bottom-navigation-height) + env(safe-area-inset-bottom));
  left: 50%;
  width: min(100%, 720px);
  gap: 6px;
  padding: 10px max(12px, env(safe-area-inset-right)) 10px max(12px, env(safe-area-inset-left));
  border-top: 1px solid var(--color-border);
  background: var(--color-surface);
  box-shadow: 0 -6px 18px var(--color-shadow-soft);
  transform: translateX(-50%);
}
.translation-recording-controls {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr)) 44px;
  gap: 6px;
}
.translation-recording-controls .translation-button {
  flex-direction: column;
  min-width: 0;
  min-height: 56px;
  gap: 4px;
  padding: 6px 4px;
  font-size: 12px;
}
.translation-recording-controls .translation-delete-recording {
  padding: 6px;
}
.translation-correct {
  border-color: var(--color-success-strong);
  background: var(--color-success-soft);
}
.translation-correct h2 {
  color: var(--color-success-text);
}
.translation-correct .translation-paragraph {
  font-weight: 600;
}
.translation-corrections {
  display: grid;
  gap: 18px;
  margin: 0;
  padding-left: 22px;
}
.translation-corrections li {
  padding-left: 4px;
  font-size: 14px;
}
.translation-corrections li::marker {
  color: var(--color-text-muted);
  font-weight: 700;
}
.translation-correction-fragments {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  overflow-wrap: anywhere;
}
.translation-correction-fragments svg {
  flex-shrink: 0;
  color: var(--color-text-muted);
}
.translation-original, .translation-fixed {
  max-width: 100%;
  padding: 4px 7px;
  border-radius: 6px;
}
.translation-original {
  background: var(--color-danger-soft);
  color: var(--color-danger-text);
}
.translation-fixed {
  background: var(--color-success-soft);
  color: var(--color-success-text);
}
.translation-corrections p {
  margin: 8px 0 0;
  color: var(--color-text-muted);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.translation-button {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 48px;
  padding: 12px;
  border: 2px solid var(--color-transparent);
  border-radius: 12px;
  font-weight: 700;
  cursor: pointer;
}
.translation-primary {
  background: var(--color-primary-soft);
  color: var(--color-primary-text);
}
.translation-secondary {
  background: var(--color-neutral-soft);
  color: var(--color-neutral-text);
}
.translation-microphone {
  background: var(--color-danger-soft);
  color: var(--color-danger-text);
}
.translation-button:hover:not(:disabled), button:focus-visible {
  border-color: var(--color-accent);
}
button:disabled {
  opacity: 0.6;
  cursor: wait;
}
.translation-recording-hint {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 12px;
  line-height: 1.5;
  text-align: center;
}
.translation-recording :deep(.audio-waveform) {
  position: static;
  width: 100%;
  min-width: 0;
  min-height: 40px;
  padding: 4px 8px;
  box-shadow: none;
}
.translation-recording :deep(.audio-waveform-canvas) {
  height: 28px;
}
.translation-status {
  display: grid;
  justify-items: center;
  gap: 12px;
  padding: 24px 12px;
  text-align: center;
  color: var(--color-text-muted);
}
.translation-status p {
  margin: 0;
  font-weight: 700;
}
.translation-status small {
  font-size: 12px;
}
.translation-error {
  padding: 12px 16px;
  border: 1px solid var(--color-danger-border);
  border-radius: 12px;
  background: var(--color-danger-soft);
  color: var(--color-danger-text);
  overflow-wrap: anywhere;
  line-height: 1.5;
}
@media (max-width: 380px) {
  .translation-card {
    padding: 14px;
  }
  .translation-hints {
    font-size: 12px;
  }
}
</style>
