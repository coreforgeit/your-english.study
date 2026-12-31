import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, computed_field

from ai.conversation import ConversationMessage
from api.schemas.conversation import ConversationActionCounts, ConversationVisitUpdate
from enums import ConversationMode


_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace('’', "'"))


class ConversationVisit(BaseModel):
    started_at: datetime
    last_activity_at: datetime
    ended_at: datetime | None = None
    used_manual: bool = False
    used_automatic: bool = False
    counts: ConversationActionCounts = Field(default_factory=ConversationActionCounts)


class ConversationMetrics(BaseModel):
    started_at: datetime
    original_topic: str
    assistant_level: str | None = None
    active_speech_ms: int = 0
    user_turn_count: int = 0
    assistant_turn_count: int = 0
    user_word_count: int = 0
    unique_word_form_count: int = 0
    timed_word_count: int = 0
    response_delay_total_ms: int = 0
    response_delay_count: int = 0
    visits: dict[UUID, ConversationVisit] = Field(default_factory=dict)

    def register_visit(self, visit_id: UUID, started_at: datetime) -> None:
        if visit_id not in self.visits:
            self.visits[visit_id] = ConversationVisit(started_at=started_at, last_activity_at=started_at)

    def update_visit(self, update: ConversationVisitUpdate, now: datetime) -> bool:
        visit = self.visits[update.visit_id]
        old_counts = visit.counts.model_dump()
        # Нарастающие счётчики можно доставлять повторно и в другом порядке.
        counts = {name: max(old_counts[name], value) for name, value in update.counts.model_dump().items()}
        used_manual = visit.used_manual or update.used_manual
        used_automatic = visit.used_automatic or update.used_automatic
        mode_changed = used_manual != visit.used_manual or used_automatic != visit.used_automatic
        ending = update.ended and visit.ended_at is None
        if not (ending or counts != old_counts or mode_changed):
            return False

        visit.counts = ConversationActionCounts(**counts)
        visit.used_manual = used_manual
        visit.used_automatic = used_automatic
        self.touch_visit(update.visit_id, now)
        if ending:
            visit.ended_at = visit.last_activity_at
        return True

    def touch_visit(self, visit_id: UUID, now: datetime) -> None:
        visit = self.visits[visit_id]
        if visit.ended_at is None:
            visit.last_activity_at = max(visit.last_activity_at, now)

    def count_messages(self, messages: list[ConversationMessage]) -> None:
        user_messages = [message['content'] for message in messages if message['role'] == 'user']
        words = [word for message in user_messages for word in _words(message)]
        self.user_turn_count = len(user_messages)
        self.assistant_turn_count = len(messages) - self.user_turn_count
        self.user_word_count = len(words)
        self.unique_word_form_count = len(set(words))

    def record_speech(self, transcript: str, duration_ms: int | None, delay_ms: int | None) -> None:
        if duration_ms:
            self.active_speech_ms += duration_ms
            self.timed_word_count += len(_words(transcript))
        if delay_ms is not None:
            self.response_delay_total_ms += delay_ms
            self.response_delay_count += 1

    @computed_field
    @property
    def ended_at(self) -> datetime | None:
        latest = max(self.visits.values(), key=lambda visit: visit.started_at, default=None)
        return latest.ended_at if latest else None

    @computed_field
    @property
    def duration_ms(self) -> int:
        return sum(
            round(((visit.ended_at or visit.last_activity_at) - visit.started_at).total_seconds() * 1000)
            for visit in self.visits.values()
        )

    @computed_field
    @property
    def mode(self) -> ConversationMode | None:
        if not self.visits:
            return None
        if any(visit.used_automatic for visit in self.visits.values()):
            if any(visit.used_manual for visit in self.visits.values()):
                return ConversationMode.MIXED
            return ConversationMode.AUTOMATIC
        return ConversationMode.MANUAL

    @computed_field
    @property
    def average_words_per_turn(self) -> float | None:
        return round(self.user_word_count / self.user_turn_count, 2) if self.user_turn_count else None

    @computed_field
    @property
    def words_per_minute(self) -> float | None:
        return round(self.timed_word_count * 60_000 / self.active_speech_ms, 2) if self.active_speech_ms else None

    @computed_field
    @property
    def average_response_delay_ms(self) -> float | None:
        return (round(self.response_delay_total_ms / self.response_delay_count, 2)
                if self.response_delay_count else None)

    @computed_field
    @property
    def actions(self) -> dict[str, int]:
        totals = dict.fromkeys(ConversationActionCounts.model_fields, 0)
        for visit in self.visits.values():
            for name, count in visit.counts.model_dump().items():
                totals[name] += count
        return totals
