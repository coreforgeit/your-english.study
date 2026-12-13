from pydantic import BaseModel, ConfigDict, Field

from enums import TranslationErrorType


class TranslationErrorHintRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    hint: str
    order: int


class TranslationErrorDefinition(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: TranslationErrorType
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    hints: list[TranslationErrorHintRead] = Field(default_factory=list)

    def prompt_data(self) -> dict[str, str]:
        return {
            'code': self.code.value,
            'name': self.name,
            'description': self.description,
        }
