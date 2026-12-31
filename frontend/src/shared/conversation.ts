export type ConversationPhase = 'idle' | 'waiting' | 'playing' | 'ready' | 'listening';

export type ConversationActionCounts = {
  replay_count: number;
  slow_replay_count: number;
  transcript_open_count: number;
  automatic_starter_count: number;
  requested_starter_count: number;
  manual_pause_count: number;
};

export type ConversationVisitUpdate = {
  visit_id: string;
  counts: ConversationActionCounts;
  used_manual: boolean;
  used_automatic: boolean;
  ended: boolean;
};
