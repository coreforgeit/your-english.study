import { onMounted, onUnmounted, watch } from 'vue';

/** Удерживает экран включённым, пока упражнение открыто и страница видима. */
export function useScreenWakeLock(isActive: () => boolean) {
  const supported = typeof navigator !== 'undefined' && 'wakeLock' in navigator
    && typeof document !== 'undefined';
  let lock: WakeLockSentinel | null = null;
  let pending = false;
  let disposed = false;

  function shouldHoldLock() {
    return !disposed && isActive() && document.visibilityState === 'visible';
  }

  async function release(sentinel: WakeLockSentinel) {
    try {
      await sentinel.release();
    } catch {
      // Система могла уже освободить блокировку при сворачивании приложения.
    }
  }

  async function update() {
    if (!supported) return;
    if (!shouldHoldLock()) {
      const previous = lock;
      lock = null;
      if (previous) await release(previous);
      return;
    }
    if (pending || (lock && !lock.released)) return;
    pending = true;
    try {
      const acquired = await navigator.wakeLock.request('screen');
      if (!shouldHoldLock()) {
        await release(acquired);
        return;
      }
      lock = acquired;
      acquired.addEventListener('release', () => {
        if (lock === acquired) lock = null;
      }, { once: true });
    } catch {
      // WebView, энергосбережение или настройки ОС могут запретить Wake Lock.
      // Отказ не должен мешать чтению текста и записи перевода.
    } finally {
      pending = false;
    }
  }

  const stopWatching = watch(isActive, () => { void update(); }, { flush: 'sync' });
  const onVisibilityChange = () => { void update(); };
  // Повторная попытка по жесту помогает WebView, требующим действия пользователя.
  const onPointerDown = () => { if (isActive()) void update(); };
  onMounted(() => {
    if (!supported) return;
    document.addEventListener('visibilitychange', onVisibilityChange);
    document.addEventListener('pointerdown', onPointerDown);
    void update();
  });
  onUnmounted(() => {
    disposed = true;
    stopWatching();
    if (supported) {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      document.removeEventListener('pointerdown', onPointerDown);
    }
    void update();
  });
}
