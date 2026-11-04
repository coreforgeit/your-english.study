from pydantic import BaseModel, ConfigDict, Field

from enums import AnswerLanguage
from services.translation_answer import TranslationCorrection
from services.translation_text import TranslationHint


class TranslationTextRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    language: AnswerLanguage = AnswerLanguage.RU


class TranslationTextRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    text: str
    level: str
    language: AnswerLanguage
    hints: list[TranslationHint]


class TranslationAnswerRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    text_id: int = Field(gt=0)
    source_text: str = Field(min_length=1, max_length=6000)
    language: AnswerLanguage


class TranslationAnswerData(BaseModel):
    transcription: str
    corrected_text: str
    errors: list[TranslationCorrection]
