from pydantic import UUID4, BaseModel, ConfigDict, Field, model_validator


class ConversationTurnData(BaseModel):
    audio_base64: str
    text: str
    answer_starters: list[str]


class ConversationActionCounts(BaseModel):
    replay_count: int = Field(default=0, ge=0, le=100_000)
    slow_replay_count: int = Field(default=0, ge=0, le=100_000)
    transcript_open_count: int = Field(default=0, ge=0, le=100_000)
    automatic_starter_count: int = Field(default=0, ge=0, le=100_000)
    requested_starter_count: int = Field(default=0, ge=0, le=100_000)
    manual_pause_count: int = Field(default=0, ge=0, le=100_000)


class ConversationVisitUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    visit_id: UUID4
    counts: ConversationActionCounts
    used_manual: bool = False
    used_automatic: bool = False
    ended: bool = False

    @model_validator(mode='after')
    def validate_replays(self) -> 'ConversationVisitUpdate':
        if self.counts.slow_replay_count > self.counts.replay_count:
            raise ValueError('Slow replays must be included in total replays')
        return self
