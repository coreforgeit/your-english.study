/** Ограничения фронтенда. Длительности заданы в миллисекундах. */
export const APP_LIMITS = {
  conversation: {
    recording: {
      maxDurationMs: 600_000,
      minDurationMs: 500,
      silenceThreshold: 0.025,
    },
    // По возрастанию уровней CEFR от A1 до C2.
    automaticSilenceMsByGrade: [10_000, 8_000, 6_000, 4_000, 3_000, 3_000],
    manualSilenceMs: 30_000,
    answerStarterDelayMs: 5_000,
  },
  translation: {
    recording: {
      // Защитный предел — 10 минут; обычная остановка происходит по тишине.
      maxDurationMs: 600_000,
      minDurationMs: 500,
      silenceDurationMs: 20_000,
      silenceThreshold: 0.025,
      stopOnInitialSilence: true,
    },
    maxAudioBytes: 25 * 1024 * 1024,
  },
  wordPractice: {
    recording: {
      maxDurationMs: 20_000,
      minDurationMs: 500,
      silenceDurationMs: 1_200,
      // Порог громкости RMS (0–1), выше которого считаем, что слышим речь.
      silenceThreshold: 0.025,
    },
    voiceAnswerTimeoutMs: 10_000,
  },
} as const;
