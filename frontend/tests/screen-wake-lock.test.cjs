const assert = require('node:assert/strict');
const { test } = require('node:test');
const vue = require('vue');
const { load } = require('./helpers/loadFrontend.cjs');

function sentinel() {
  const lock = new EventTarget();
  lock.released = false;
  lock.releaseCalls = 0;
  lock.release = async () => {
    lock.releaseCalls++;
    lock.released = true;
    lock.dispatchEvent(new Event('release'));
  };
  return lock;
}

function mount(t, { request, supported = true, initiallyActive = false } = {}) {
  const locks = [];
  const requests = [];
  const document = new EventTarget();
  document.visibilityState = 'visible';
  const active = vue.ref(initiallyActive);
  const navigator = supported ? { wakeLock: { request: (type) => {
    requests.push(type);
    if (request) return request();
    const lock = sentinel();
    locks.push(lock);
    return Promise.resolve(lock);
  } } } : {};
  const { useScreenWakeLock } = load('src/shared/useScreenWakeLock.ts', {}, { navigator, document });
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => null, nextSibling: () => null,
  });
  let unmounted = false;
  const app = renderer.createApp({ setup() { useScreenWakeLock(() => active.value); return () => null; } });
  app.mount({});
  const unmount = () => { if (!unmounted) { unmounted = true; app.unmount(); } };
  t.after(unmount);
  return {
    active, locks, requests, unmount,
    visibility(state) { document.visibilityState = state; document.dispatchEvent(new Event('visibilitychange')); },
    tap() { document.dispatchEvent(new Event('pointerdown')); },
  };
}

async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

test('screen stays awake only after activation and releases when the exercise ends', async (t) => {
  const h = mount(t);
  await flush();
  assert.equal(h.requests.length, 0);
  h.active.value = true;
  await flush();
  assert.deepEqual(h.requests, ['screen']);
  h.tap();
  await flush();
  assert.equal(h.requests.length, 1);
  h.active.value = false;
  await flush();
  assert.equal(h.locks[0].releaseCalls, 1);
});

test('backgrounding releases the lock and returning reacquires it', async (t) => {
  const h = mount(t, { initiallyActive: true });
  await flush();
  h.visibility('hidden');
  await flush();
  assert.equal(h.locks[0].released, true);
  h.tap();
  assert.equal(h.requests.length, 1);
  h.visibility('visible');
  await flush();
  assert.equal(h.requests.length, 2);
  assert.equal(h.locks[1].released, false);
  h.unmount();
  await flush();
  assert.equal(h.locks[1].released, true);
  h.visibility('visible');
  h.tap();
  assert.equal(h.requests.length, 2);
});

test('late acquisition after leaving the page or hiding it is released immediately', async (t) => {
  for (const leavePage of [false, true]) {
    let resolveRequest;
    const lock = sentinel();
    const h = mount(t, { initiallyActive: true, request: () => new Promise((resolve) => { resolveRequest = resolve; }) });
    if (leavePage) h.unmount();
    else h.visibility('hidden');
    resolveRequest(lock);
    await flush();
    assert.equal(lock.released, true);
  }
});

test('rejection is harmless and a user gesture can retry without concurrent requests', async (t) => {
  let attempts = 0;
  const lock = sentinel();
  const h = mount(t, { initiallyActive: true, request: async () => {
    if (++attempts === 1) throw new Error('NotAllowedError');
    return lock;
  } });
  await flush();
  h.tap();
  h.tap();
  await flush();
  assert.equal(attempts, 2);
  assert.equal(lock.released, false);
});

test('a system-released lock can be requested again on interaction', async (t) => {
  const h = mount(t, { initiallyActive: true });
  await flush();
  await h.locks[0].release();
  h.tap();
  await flush();
  assert.equal(h.requests.length, 2);
  assert.equal(h.locks[1].released, false);
});

test('unsupported browsers keep the exercise working without wake lock requests', async (t) => {
  const h = mount(t, { supported: false, initiallyActive: true });
  h.visibility('hidden');
  h.visibility('visible');
  h.tap();
  h.active.value = false;
  await flush();
  assert.equal(h.requests.length, 0);
});
