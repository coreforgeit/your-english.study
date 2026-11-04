from pydantic import BaseModel, ConfigDict, Field


class TranslationTextViewedTask(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    user_id: int = Field(gt=0)
    text_id: int = Field(gt=0)
    session_id: str = Field(min_length=1, max_length=64)
