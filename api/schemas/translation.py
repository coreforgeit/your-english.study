import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from enums import AnswerLanguage
from services.translation_answer import TranslationCorrection
from services.translation_error_types import TranslationErrorDefinition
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
    practice_error: TranslationErrorDefinition | None = None


class TranslationAnswerRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    text_id: int = Field(gt=0)
    source_text: str = Field(min_length=1, max_length=6000)
    language: AnswerLanguage


class TranslationAnswerData(BaseModel):
    transcription: str
    corrected_text: str
    errors: list[TranslationCorrection]


class TranslationTranscriptRequest(TranslationAnswerRequest):
    transcription: str = Field(min_length=1, max_length=10000)


class WordTranslationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    word: str = Field(min_length=1, max_length=255)
    language: AnswerLanguage

    @field_validator('word')
    @classmethod
    def normalize_whitespace(cls, value: str) -> str:
        return ' '.join(value.split())

    @model_validator(mode='after')
    def validate_source_language(self) -> Self:
        has_russian = re.search('[а-яёА-ЯЁ]', self.word) is not None
        if self.language == AnswerLanguage.RU:
            if not has_russian:
                raise ValueError('Russian source text is required')
        elif has_russian or re.search('[a-zA-Z]', self.word) is None:
            raise ValueError('English source text is required')
        return self


class WordTranslationData(BaseModel):
    word: str
    translations: list[str]
