import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


def normalize_translation_word(value: str) -> str:
    return ' '.join(value.split()).casefold()


class WordTranslationEntry(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, hide_input_in_errors=True)

    word: str = Field(min_length=1, max_length=255)
    part_of_speech: str = Field(min_length=1, max_length=100)
    translations: list[str] = Field(min_length=1, max_length=20)

    @field_validator('word', 'part_of_speech')
    @classmethod
    def normalize_english(cls, value: str) -> str:
        value = normalize_translation_word(value)
        if not re.search('[a-z]', value) or re.search('[а-яё]', value):
            raise ValueError('English text is required')
        return value

    @field_validator('translations')
    @classmethod
    def validate_translations(cls, values: list[str]) -> list[str]:
        result: list[str] = []
        for value in values:
            value = ' '.join(value.split())
            if not 1 <= len(value) <= 255 or not re.search('[а-яёА-ЯЁ]', value):
                raise ValueError('A Russian translation of up to 255 characters is required')
            if value.casefold() not in {item.casefold() for item in result}:
                result.append(value)
        return result


class WordTranslationResult(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)

    is_appropriate: bool
    entries: list[WordTranslationEntry] = Field(max_length=10)


class CachedWordTranslation(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)

    translations: list[str] = Field(min_length=1)
    word_ids: list[Annotated[int, Field(gt=0, strict=True)]] = Field(min_length=1)

    @field_validator('word_ids')
    @classmethod
    def validate_word_ids(cls, values: list[int]) -> list[int]:
        if any(value <= 0 for value in values) or len(set(values)) != len(values):
            raise ValueError('Unique positive word IDs are required')
        return values

    @field_validator('translations')
    @classmethod
    def validate_translations(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 255 for value in values):
            raise ValueError('Non-empty translations of up to 255 characters are required')
        return values
