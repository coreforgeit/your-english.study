from pydantic import BaseModel, ConfigDict

from enums import AnswerLanguage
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
