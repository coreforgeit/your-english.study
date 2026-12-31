import { reportConversationVisit } from '@/features/conversation/api/conversationApi';
import { ApiError } from '@/shared/api/client';
import type { ConversationActionCounts } from '@/shared/conversation';

export function createConversationMetrics() {
  const id = crypto.randomUUID();
  const counts: ConversationActionCounts = {
    replay_count: 0,
    slow_replay_count: 0,
    transcript_open_count: 0,
    automatic_starter_count: 0,
    requested_starter_count: 0,
    manual_pause_count: 0,
  };
  let usedManual = false;
  let usedAutomatic = false;
  let registered = false;
  let flushTimer: ReturnType<typeof setTimeout> | null = null;

  function flush(ended = false) {
    if (flushTimer !== null) clearTimeout(flushTimer);
    flushTimer = null;
    if (!registered) return;
    // Следующий снимок включает предыдущие события даже после сетевого сбоя.
    const update = {
      visit_id: id, counts: { ...counts }, used_manual: usedManual, used_automatic: usedAutomatic, ended,
    };
    void reportConversationVisit(update, ended).catch((error: unknown) => {
      if (ended && error instanceof ApiError && (error.kind === 'network' || (error.status ?? 0) >= 500)) {
        return reportConversationVisit(update, true).catch(() => {});
      }
    });
  }

  function scheduleFlush() {
    if (registered && flushTimer === null) flushTimer = setTimeout(flush, 800);
  }

  function increment(action: keyof ConversationActionCounts) {
    counts[action] += 1;
    scheduleFlush();
  }

  function recordMode(automatic: boolean) {
    if (automatic ? usedAutomatic : usedManual) return;
    if (automatic) usedAutomatic = true;
    else usedManual = true;
    scheduleFlush();
  }

  function register() {
    registered = true;
  }

  return { id, register, increment, recordMode, finish: () => flush(true) };
}
