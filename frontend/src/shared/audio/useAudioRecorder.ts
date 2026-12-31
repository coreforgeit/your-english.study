import { onUnmounted, ref, shallowRef } from 'vue';
export type RecordingStopReason = 'manual' | 'silence' | 'duration';
export type RecordingLimits = {
  maxDurationMs: number;
  minDurationMs: number;
  silenceDurationMs: number;
  silenceThreshold: number;
  // Для длинных ответов учитываем тишину даже до первого произнесённого слова.
  stopOnInitialSilence?: boolean;
};
export type RecordedAudio = {
  blob: Blob;
  reason: RecordingStopReason;
  hasVoice: boolean;
  activeSpeechMs: number;
  firstSpeechAt: number | null;
};
type FinishAudioCapture = (discard: boolean) => Promise<void>;
type AttachAudioCapture = (source: MediaStreamAudioSourceNode) => Promise<FinishAudioCapture>;
type ActiveRecording = {
  recorder: MediaRecorder;
  chunks: BlobPart[];
  reason: RecordingStopReason;
  hasVoice: boolean;
  activeSpeechMs: number;
  firstSpeechAt: number | null;
  onComplete: (result: RecordedAudio) => void;
  finishCapture?: FinishAudioCapture;
  captureFinished?: Promise<void>;
};

const voiceAudioBitsPerSecond = 48_000;
const voiceAudioConstraints: MediaTrackConstraints = {
  channelCount: { ideal: 1 },
  sampleRate: { ideal: 48_000 },
  echoCancellation: { ideal: true },
  noiseSuppression: { ideal: true },
  autoGainControl: { ideal: true },
};
const voiceMimeTypes = ['audio/webm;codecs=opus', 'audio/webm'];


export function readAudioLevel(analyser: AnalyserNode, samples: Uint8Array<ArrayBuffer>) {
  analyser.getByteTimeDomainData(samples);
  let sum = 0;
  for (const value of samples) {
    const normalized = (value - 128) / 128;
    sum += normalized * normalized;
  }
  return Math.sqrt(sum / samples.length);
}


export function useAudioRecorder(limits: RecordingLimits) {
  const isRecording = ref(false);
  const isStartingRecording = ref(false);
  const isPaused = ref(false);
  const recordingStream = shallowRef<MediaStream | null>(null);
  const recordingAudioContext = shallowRef<AudioContext | null>(null);
  const recordingAnalyser = shallowRef<AnalyserNode | null>(null);
  const voiceDetectionFrame = ref<number | null>(null);
  let recordingSource: MediaStreamAudioSourceNode | null = null;
  let ownsAudioContext = false;
  let recordingTimeout: ReturnType<typeof setTimeout> | null = null;
  let activeRecording: ActiveRecording | null = null;
  let recordingRequest = 0;
  let isUnmounted = false;
  let voiceDetected = false;
  let silenceStartedAt: number | null = null;
  let recordingStartedAt = 0;
  let remainingDurationMs = 0;

  function setRecordingStreamEnabled(enabled: boolean) {
    recordingStream.value?.getAudioTracks().forEach((track) => {
      track.enabled = enabled;
    });
  }

  async function getRecordingStream() {
    if (recordingStream.value && recordingStream.value.active) {
      setRecordingStreamEnabled(true);
      return recordingStream.value;
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: voiceAudioConstraints,
    });
    recordingStream.value = stream;
    setRecordingStreamEnabled(true);

    return stream;
  }

  function createVoiceMediaRecorder(stream: MediaStream) {
    const mimeType = voiceMimeTypes.find((type) => MediaRecorder.isTypeSupported(type));
    const options: MediaRecorderOptions = {
      audioBitsPerSecond: voiceAudioBitsPerSecond,
      ...(mimeType ? { mimeType } : {}),
    };

    try {
      return new MediaRecorder(stream, options);
    } catch (error) {
      if (!(error instanceof DOMException) || error.name !== 'NotSupportedError') {
        throw error;
      }

      console.warn(
        'Настройки аудиозаписи:',
        'WebView не поддерживает выбранные настройки записи, используются настройки по умолчанию.',
      );
      return new MediaRecorder(stream);
    }
  }

  function releaseRecordingStream() {
    recordingStream.value?.getTracks().forEach((track) => track.stop());
    recordingStream.value = null;
  }

  function cancelVoiceFrame() {
    if (voiceDetectionFrame.value !== null) {
      cancelAnimationFrame(voiceDetectionFrame.value);
      voiceDetectionFrame.value = null;
    }
  }

  function stopVoiceDetection(captureFinished?: Promise<void>) {
    cancelVoiceFrame();
    const context = ownsAudioContext ? recordingAudioContext.value : null;
    const source = recordingSource;
    const dispose = () => {
      source?.disconnect();
      void context?.close().catch((error: unknown) => {
        console.error('Ошибка закрытия аудиоконтекста:', error);
      });
    };
    if (captureFinished) void captureFinished.finally(dispose);
    else dispose();
    recordingSource = null;
    recordingAudioContext.value = null;
    recordingAnalyser.value = null;
    voiceDetected = false;
    silenceStartedAt = null;
    recordingStartedAt = 0;
  }

  function startVoiceDetection() {
    const analyser = recordingAnalyser.value;
    const recording = activeRecording;

    if (!analyser || !recording) {
      return;
    }

    const samples = new Uint8Array(analyser.fftSize);
    let previousVoiceAt: number | null = null;
    const checkVoice = () => {
      const volume = readAudioLevel(analyser, samples);
      const now = performance.now();
      if (previousVoiceAt !== null) {
        // Долгий промежуток между кадрами при свёрнутом приложении не считаем речью.
        recording.activeSpeechMs += Math.min(now - previousVoiceAt, 100);
      }
      previousVoiceAt = null;

      if (volume >= limits.silenceThreshold) {
        previousVoiceAt = now;
        recording.firstSpeechAt ??= now;
        voiceDetected = true;
        silenceStartedAt = null;
      } else if (voiceDetected || limits.stopOnInitialSilence) {
        silenceStartedAt ??= now;

        if (
          now - silenceStartedAt >= limits.silenceDurationMs &&
          now - recordingStartedAt >= limits.minDurationMs
        ) {
          stopRecording('silence');
          return;
        }
      }

      voiceDetectionFrame.value = requestAnimationFrame(checkVoice);
    };

    voiceDetectionFrame.value = requestAnimationFrame(checkVoice);
  }


  function clearRecordingTimeout() {
    if (recordingTimeout !== null) {
      clearTimeout(recordingTimeout);
      recordingTimeout = null;
    }
  }

  function startRecordingTimers() {
    recordingStartedAt = performance.now();
    silenceStartedAt = null;
    recordingTimeout = setTimeout(() => stopRecording('duration'), remainingDurationMs);
    startVoiceDetection();
  }

  function pauseRecording() {
    if (activeRecording?.recorder.state !== 'recording') return;
    activeRecording.recorder.pause();
    remainingDurationMs = Math.max(0, remainingDurationMs - (performance.now() - recordingStartedAt));
    clearRecordingTimeout();
    cancelVoiceFrame();
    setRecordingStreamEnabled(false);
    isPaused.value = true;
  }

  function resumeRecording() {
    if (activeRecording?.recorder.state !== 'paused') return;
    setRecordingStreamEnabled(true);
    activeRecording.recorder.resume();
    isPaused.value = false;
    startRecordingTimers();
  }

  function stopRecording(reason: RecordingStopReason = 'manual', discard = false) {
    clearRecordingTimeout();
    const recording = activeRecording;
    activeRecording = null;
    if (recording) {
      recording.captureFinished = recording.finishCapture?.(discard);
      recording.reason = reason;
      recording.hasVoice = voiceDetected;
      if (discard) {
        recording.recorder.onstop = null;
        recording.recorder.ondataavailable = null;
      }
      if (recording.recorder.state !== 'inactive') {
        recording.recorder.stop();
      }
    }
    stopVoiceDetection(recording?.captureFinished);
    setRecordingStreamEnabled(false);
    isRecording.value = false;
    isPaused.value = false;
  }

  function releaseRecording() {
    recordingRequest += 1;
    stopRecording('manual', true);
    releaseRecordingStream();
  }

  async function startRecording(
    onComplete: (result: RecordedAudio) => void,
    attachCapture?: AttachAudioCapture,
    sharedContext?: AudioContext,
  ) {
    if (isUnmounted || isStartingRecording.value || isRecording.value) {
      return;
    }
    isStartingRecording.value = true;
    const request = recordingRequest;
    try {
      const stream = await getRecordingStream();
      if (request !== recordingRequest) {
        releaseRecordingStream();
        return;
      }

      const recorder = createVoiceMediaRecorder(stream);
      const audioContext = sharedContext ?? new AudioContext();
      ownsAudioContext = sharedContext === undefined;
      recordingAudioContext.value = audioContext;
      const source = audioContext.createMediaStreamSource(stream);
      recordingSource = source;
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);
      recordingAnalyser.value = analyser;

      const recording: ActiveRecording = {
        recorder, chunks: [], reason: 'manual', hasVoice: false, activeSpeechMs: 0, firstSpeechAt: null, onComplete,
      };
      activeRecording = recording;
      if (attachCapture) {
        const finishCapture = await attachCapture(source);
        if (isUnmounted || activeRecording !== recording) {
          await finishCapture(true);
          return;
        }
        recording.finishCapture = finishCapture;
      }
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) recording.chunks.push(event.data);
      };
      recorder.onstop = async () => {
        if (recording.captureFinished) await recording.captureFinished;
        if (request !== recordingRequest) return;
        const blob = new Blob(recording.chunks, { type: recorder.mimeType || 'audio/webm' });
        recording.onComplete({
          blob, reason: recording.reason, hasVoice: recording.hasVoice,
          activeSpeechMs: Math.round(recording.activeSpeechMs), firstSpeechAt: recording.firstSpeechAt,
        });
      };
      recorder.start();
      voiceDetected = false;
      remainingDurationMs = limits.maxDurationMs;
      isRecording.value = true;
      // Таймер работает и без речи, и без кадров визуализатора.
      startRecordingTimers();
    } catch (error) {
      stopRecording('manual', true);
      releaseRecordingStream();
      throw error;
    } finally {
      isStartingRecording.value = false;
    }
  }

  onUnmounted(() => {
    isUnmounted = true;
    releaseRecording();
  });

  return {
    isRecording, isStartingRecording, isPaused, recordingAnalyser,
    startRecording, pauseRecording, resumeRecording, stopRecording, releaseRecording,
  };
}
