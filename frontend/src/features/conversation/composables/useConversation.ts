import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';

import { requestConversationTurn } from '@/features/conversation/api/conversationApi';
import { getApiErrorMessage } from '@/shared/api/client';
import { useAudioRecorder } from '@/shared/audio/useAudioRecorder';
import type { ConversationPhase } from '@/shared/conversation';
import { APP_LIMITS } from '@/shared/limits';

type ConversationRun = { context: AudioContext; controller: AbortController; lastReply: AudioBuffer | null };

export function useConversation() {
  const phase = ref<ConversationPhase>('idle');
  const automatic = ref(false);
  const error = ref<string | null>(null);
  const playbackAnalyser = shallowRef<AnalyserNode | null>(null);
  let currentRun: ConversationRun | null = null;

  const { recording, automaticSilenceMs, manualSilenceMs } = APP_LIMITS.conversation;
  const recorder = useAudioRecorder({
    ...recording,
    get silenceDurationMs() { return automatic.value ? automaticSilenceMs : manualSilenceMs; },
  });
  const canReplay = computed(() => phase.value === 'ready' ||
    (phase.value === 'listening' && recorder.isRecording.value));

  function stop() {
    const run = currentRun;
    currentRun = null;
    run?.controller.abort();
    recorder.releaseRecording();
    playbackAnalyser.value = null;
    void run?.context.close().catch(() => {});
    phase.value = 'idle';
  }

  function fail(message: string) {
    stop();
    error.value = message;
  }

  function prepareForAnswer() {
    phase.value = 'ready';
    if (automatic.value) void startRecording();
  }

  async function startRecording() {
    const run = currentRun;
    if (!run || phase.value !== 'ready') return;
    phase.value = 'listening';
    try {
      await recorder.startRecording(({ blob, reason, hasVoice }) => {
        if (currentRun !== run) return;
        if (!hasVoice || blob.size === 0) {
          prepareForAnswer();
        } else if (reason === 'duration') {
          // TODO: Отправлять длинные реплики частями и проверять задержку на реальных устройствах.
          fail('Запись достигла предела в 10 минут. Откройте разговор и попробуйте более короткую реплику.');
        } else {
          void playTurn(run, blob);
        }
      }, undefined, run.context);
    } catch {
      if (currentRun === run) fail('Не удалось начать запись. Проверьте доступ к микрофону.');
    }
  }

  function playReply(run: ConversationRun, buffer: AudioBuffer, resumeAfterPlayback = false) {
    const source = run.context.createBufferSource();
    const analyser = run.context.createAnalyser();
    source.buffer = buffer;
    source.connect(analyser);
    analyser.connect(run.context.destination);
    source.onended = () => {
      source.disconnect();
      analyser.disconnect();
      if (currentRun !== run) return;
      playbackAnalyser.value = null;
      if (recorder.isRecording.value) {
        phase.value = 'listening';
        if (resumeAfterPlayback || automatic.value) recorder.resumeRecording();
      } else {
        prepareForAnswer();
      }
    };
    playbackAnalyser.value = analyser;
    phase.value = 'playing';
    source.start();
  }

  async function playTurn(run: ConversationRun, audio?: Blob) {
    phase.value = 'waiting';
    try {
      const reply = await requestConversationTurn(run.controller.signal, audio);
      if (currentRun !== run) return;
      const buffer = await run.context.decodeAudioData(await reply.arrayBuffer());
      if (currentRun !== run) return;

      run.lastReply = buffer;
      playReply(run, buffer);
    } catch (cause) {
      if (currentRun === run) fail(getApiErrorMessage(cause, 'Не удалось воспроизвести ответ.'));
    }
  }

  function replay() {
    const run = currentRun;
    if (!run?.lastReply || !canReplay.value) return;
    const resumeAfterPlayback = recorder.isRecording.value && !recorder.isPaused.value;
    try {
      if (resumeAfterPlayback) recorder.pauseRecording();
      playReply(run, run.lastReply, resumeAfterPlayback);
    } catch {
      fail('Не удалось повторить реплику.');
    }
  }

  async function start() {
    if (currentRun || recorder.isStartingRecording.value) return;
    automatic.value = false;
    error.value = null;
    let context: AudioContext;
    try {
      context = new AudioContext();
    } catch {
      fail('В этом браузере недоступна работа со звуком.');
      return;
    }

    const run: ConversationRun = { context, controller: new AbortController(), lastReply: null };
    currentRun = run;
    phase.value = 'waiting';
    try {
      // TODO: Проверить разблокировку звука, форматы записи и разрешение микрофона в Telegram на iOS и Android.
      await context.resume();
    } catch {
      if (currentRun === run) fail('Не удалось включить звук.');
      return;
    }
    if (currentRun === run) await playTurn(run);
  }

  function togglePause() {
    if (recorder.isPaused.value) recorder.resumeRecording();
    else recorder.pauseRecording();
  }

  function send() {
    recorder.stopRecording();
  }

  watch(automatic, (enabled) => {
    if (!enabled) return;
    if (phase.value === 'ready') void startRecording();
    if (phase.value === 'listening' && recorder.isPaused.value) recorder.resumeRecording();
  });
  onBeforeUnmount(stop);

  return {
    phase, automatic, error, playbackAnalyser, canReplay,
    isRecording: recorder.isRecording, isStartingRecording: recorder.isStartingRecording,
    isPaused: recorder.isPaused, recordingAnalyser: recorder.recordingAnalyser,
    start, stop, startRecording, togglePause, send, replay,
  };
}
