import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

from enums import TranslationErrorType


class TranslationPracticeErrors(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)

    error_types: list[TranslationErrorType] = Field(min_length=1, max_length=5)

    @field_validator('error_types')
    @classmethod
    def require_unique_errors(cls, value: list[TranslationErrorType]) -> list[TranslationErrorType]:
        if len(set(value)) != len(value):
            raise ValueError('Practice error types must be unique')
        return value


class TranslationHint(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    word: str = Field(min_length=1, max_length=255)
    pronunciation: str = Field(min_length=1, max_length=255)
    translation: str = Field(min_length=1, max_length=255)

    @field_validator('word')
    @classmethod
    def normalize_word(cls, value: str) -> str:
        value = ' '.join(value.casefold().split())
        if re.fullmatch(r"[a-z]+(?:[ '\-][a-z]+)*", value) is None:
            raise ValueError('Hint word must be an English word or phrase')
        return value

    @field_validator('translation')
    @classmethod
    def require_russian_translation(cls, value: str) -> str:
        if re.search('[а-яёА-ЯЁ]', value) is None:
            raise ValueError('Hint translation must contain Russian text')
        return value


class TranslationTextContent(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=6000)
    hints: list[TranslationHint] = Field(min_length=1, max_length=12)

    @field_validator('hints')
    @classmethod
    def require_unique_hints(cls, value: list[TranslationHint]) -> list[TranslationHint]:
        if len({hint.word for hint in value}) != len(value):
            raise ValueError('Hint words must be unique')
        return value
