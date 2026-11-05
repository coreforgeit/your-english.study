from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from services.translation_answer import TranslationCorrection


class TranslationTextViewedTask(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    user_id: int = Field(gt=0)
    text_id: int = Field(gt=0)
    session_id: str = Field(min_length=1, max_length=64)
    shown_at: Annotated[AwareDatetime, Field(strict=False)] | None = None


class RecordTranslationErrorsTask(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)

    answer_id: UUID
    user_id: int = Field(gt=0, strict=True)
    text_id: int = Field(gt=0, strict=True)
    errors: list[TranslationCorrection] = Field(min_length=1, max_length=50)
