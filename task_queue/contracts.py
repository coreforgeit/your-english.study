from typing import Annotated, Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from services.translation_answer import TranslationCorrection
from services.translation_error_catalog import load_legacy_error_mapping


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

    @field_validator('errors', mode='before')
    @classmethod
    def normalize_pending_legacy_errors(cls, value: Any) -> Any:
        # RabbitMQ may still contain deliveries queued by the previous API version.
        if not isinstance(value, list):
            return value
        mapping = load_legacy_error_mapping()
        return [
            error | {'error_type': mapping[error['error_type']].code.value}
            if isinstance(error, dict) and isinstance(error.get('error_type'), str)
            and error['error_type'] in mapping else error
            for error in value
        ]
