const assert = require('node:assert/strict');
const { test } = require('node:test');
const vue = require('vue');
const { load } = require('./helpers/loadFrontend.cjs');

const source = {
  id: 17, text: 'Я сравниваю цены.', level: 'B1', language: 'ru',
  hints: [{ word: 'compare prices', pronunciation: '/kəmˈper ˈpraɪsɪz/', translation: 'сравнивать цены' }],
};
const result = {
  transcription: 'I comparing price.', corrected_text: 'I am comparing prices.',
  errors: [{ original: 'I comparing', corrected: 'I am comparing', comment: 'Нужен am.', error_type: 'present_continuous' }],
};

test('translation API sends source language, original text and audio according to OpenAPI', async () => {
  const calls = [];
  const api = load('src/features/translation/api/translationApi.ts', {
    '@/shared/config': { BACKEND_URL: 'https://example.test' },
  }, {
    fetch: async (url, init) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ data: url.endsWith('/text') ? source : result }), {
        headers: { 'Content-Type': 'application/json' },
      });
    },
  });
  const text = await api.fetchTranslationText('ru');
  const answer = await api.checkTranslationAnswer(text, new Blob(['voice'], { type: 'audio/webm' }));
  assert.equal(calls[0].url, 'https://example.test/api/telegram-app/translation/text');
  assert.deepEqual(JSON.parse(calls[0].init.body), { language: 'ru' });
  assert.equal(calls[1].url, 'https://example.test/api/telegram-app/translation/answer');
  assert.equal(calls[1].init.method, 'POST');
  assert.equal(calls[1].init.credentials, 'include');
  assert.equal(calls[1].init.headers.has('Content-Type'), false);
  const body = calls[1].init.body;
  assert.deepEqual([...body.keys()], ['text_id', 'source_text', 'language', 'audio_file']);
  assert.equal(body.get('text_id'), '17');
  assert.equal(body.get('source_text'), source.text);
  assert.equal(body.get('language'), 'ru');
  assert.equal(await body.get('audio_file').text(), 'voice');
  assert.equal(answer.transcription, result.transcription);
  assert.equal(answer.errors[0].comment, 'Нужен am.');
  assert.equal(api.translationAnswerSchema.safeParse({ ...result, errors: [{}] }).success, false);
});

function mountSession(t, api) {
  let completeRecording;
  const isRecording = vue.ref(false);
  const recorder = {
    isRecording, isStartingRecording: vue.ref(false), recordingAnalyser: vue.ref(null),
    startRecording: async (callback) => { completeRecording = callback; isRecording.value = true; },
    stopRecording: () => {
      isRecording.value = false;
      completeRecording({ blob: new Blob(['voice']), reason: 'manual' });
    },
  };
  const { useTranslationSession } = load('src/features/translation/composables/useTranslationSession.ts', {
    '@/shared/config': { BACKEND_URL: 'https://example.test' },
    '@/features/translation/api/translationApi': api,
    '@/shared/audio/useAudioRecorder': { useAudioRecorder: (limits) => {
      assert.equal(limits.silenceDurationMs, 20_000);
      return recorder;
    } },
  }, { AbortController });
  let state;
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => null, nextSibling: () => null,
  });
  const app = renderer.createApp({ setup() { state = useTranslationSession(); return () => null; } });
  app.mount({});
  t.after(() => app.unmount());
  return { state, unmount: () => app.unmount() };
}

async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

test('voice answer shows checking state, retains source and displays backend result', async (t) => {
  let resolveAnswer;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: () => new Promise((resolve) => { resolveAnswer = resolve; }),
  });
  await flush();
  await h.state.startRecording();
  h.state.finishRecording();
  assert.equal(h.state.isChecking.value, true);
  await h.state.generateText('en');
  assert.equal(h.state.sourceLanguage.value, 'ru');
  resolveAnswer(result);
  await flush();
  assert.equal(h.state.text.value.id, 17);
  assert.equal(h.state.answer.value.corrected_text, result.corrected_text);
  assert.equal(h.state.recordedAudio.value, null);
});

test('failed check keeps audio for retry; new language clears the previous answer', async (t) => {
  let attempts = 0;
  const h = mountSession(t, {
    fetchTranslationText: async (language) => ({ ...source, language }),
    checkTranslationAnswer: async () => {
      if (++attempts === 1) throw new Error('network');
      return result;
    },
  });
  await flush();
  await h.state.startRecording();
  h.state.finishRecording();
  await flush();
  assert.ok(h.state.recordedAudio.value);
  assert.ok(h.state.errorMessage.value);
  await h.state.submitRecording();
  assert.equal(attempts, 2);
  assert.ok(h.state.answer.value);
  await h.state.generateText('en');
  assert.equal(h.state.sourceLanguage.value, 'en');
  assert.equal(h.state.answer.value, null);
});

test('leaving the page aborts the request and ignores a late check result', async (t) => {
  let resolveAnswer;
  let signal;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: (_text, _audio, requestSignal) => {
      signal = requestSignal;
      return new Promise((resolve) => { resolveAnswer = resolve; });
    },
  });
  await flush();
  await h.state.startRecording();
  h.state.finishRecording();
  h.unmount();
  assert.equal(signal.aborted, true);
  resolveAnswer(result);
  await flush();
  assert.equal(h.state.answer.value, null);
});
