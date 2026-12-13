const assert = require('node:assert/strict');
const { test } = require('node:test');
const vue = require('vue');
const { load } = require('./helpers/loadFrontend.cjs');

const practiceError = {
  code: 'G01', name: 'Артикли', description: 'употребление артиклей a, an и the',
  hints: [
    { id: 3, hint: '<strong>The</strong><br>Знакомый предмет.', order: 2 },
    { id: 1, hint: '<strong>A / an</strong><br><em>I need a pen.</em>', order: 1 },
    { id: 2, hint: 'Без артикля', order: 2 },
  ],
};

function mountRule(t, initial = practiceError) {
  const component = load('src/features/translation/components/TranslationPracticeRule.vue', {
    '@lucide/vue': {}, 'primevue/dialog': {},
  }).default;
  const props = vue.reactive({ practiceError: initial, isLoading: false });
  let state;
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => null, nextSibling: () => null,
  });
  const app = renderer.createApp({
    setup() {
      state = component.setup(props, { expose() {} });
      return () => null;
    },
  });
  app.mount({});
  t.after(() => app.unmount());
  return { state, props };
}

test('rule cards use response order and support bounded paging without changing API data', (t) => {
  const { state } = mountRule(t);
  state.openHints();
  assert.equal(state.showHints.value, true);
  assert.equal(state.currentHint.value.id, 1);
  state.changeHint(-1);
  assert.equal(state.hintIndex.value, 0);
  state.changeHint(1);
  assert.equal(state.currentHint.value.id, 2);
  state.changeHint(1);
  assert.equal(state.currentHint.value.id, 3);
  state.changeHint(1);
  assert.equal(state.hintIndex.value, 2);
  assert.deepEqual(practiceError.hints.map((hint) => hint.id), [3, 1, 2]);
  state.showHints.value = false;
  state.openHints();
  assert.equal(state.currentHint.value.id, 1);
});

test('a new exercise closes the old cards and resets the selected page', async (t) => {
  const { state, props } = mountRule(t);
  state.openHints();
  state.changeHint(1);
  props.practiceError = { code: 'G02', name: 'Предлоги', description: 'выбор предлога', hints: [] };
  await vue.nextTick();
  assert.equal(state.showHints.value, false);
  assert.equal(state.hintIndex.value, 0);
  assert.equal(state.currentHint.value, null);
  state.openHints();
  assert.equal(state.showHints.value, false);
});

test('loading closes the cards; exercises without a rule cannot open an empty dialog', async (t) => {
  const { state, props } = mountRule(t);
  state.openHints();
  props.isLoading = true;
  await vue.nextTick();
  assert.equal(state.showHints.value, false);
  state.openHints();
  assert.equal(state.showHints.value, false);
  const general = mountRule(t, null);
  general.state.openHints();
  assert.equal(general.state.showHints.value, false);
});

test('hint formatting preserves rule markup and escapes tags with executable attributes', () => {
  const { formatPracticeHint } = load('src/features/translation/formatPracticeHint.ts');
  const rule = '<strong>A / an</strong><br><em>I need a pen.</em>';
  assert.equal(formatPracticeHint(rule), rule);
  assert.equal(formatPracticeHint('A & B'), 'A &amp; B');
  for (const html of ['<img src=x onerror=alert(1)>', '<strong onclick="alert(1)">x</strong>', '<script>alert(1)</script>']) {
    assert.equal(/<(?:img|script|strong\s)/i.test(formatPracticeHint(html)), false);
    assert.ok(formatPracticeHint(html).includes('&lt;'));
  }
});

test('the translation screen requests Russian even when the retained session direction is English', async (t) => {
  const calls = [];
  const component = load('src/views/TranslationView.vue', {
    '@lucide/vue': {},
    '@/features/translation/composables/useTranslationSession': {
      useTranslationSession: () => ({
        sourceLanguage: vue.ref('en'), showStartDialog: vue.ref(true), text: vue.ref(null),
        answer: vue.ref(null), isLoading: vue.ref(false),
        generateText: async (language) => { calls.push(language); },
      }),
    },
  }).default;
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => null, nextSibling: () => null,
  });
  let state;
  const app = renderer.createApp({ setup() {
    state = component.setup({}, { expose() {} });
    return () => null;
  } });
  app.mount({});
  t.after(() => app.unmount());
  await state.generateRussianText();
  await state.generateRussianText();
  assert.deepEqual(calls, ['ru', 'ru']);
});
