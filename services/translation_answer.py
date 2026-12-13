from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from enums import TranslationErrorType


class TranslationCorrection(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, hide_input_in_errors=True)

    original: str = Field(max_length=10000)
    corrected: str = Field(max_length=10000)
    comment: str = Field(min_length=1, max_length=1000)
    error_type: TranslationErrorType

    @model_validator(mode='after')
    def validate_correction(self) -> Self:
        # The category describes the rule, not whether the correction inserts or deletes text.
        # For example, removing an extra article must stay G01 rather than M03.
        if self.original == self.corrected:
            raise ValueError('A correction must change the fragment')
        return self


class TranslationAnswerCheckResult(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, hide_input_in_errors=True)

    corrected_text: str = Field(min_length=1, max_length=10000)
    errors: list[TranslationCorrection] = Field(max_length=50)
