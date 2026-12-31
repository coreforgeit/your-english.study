from pydantic import BaseModel


class ConversationTurnData(BaseModel):
    audio_base64: str
    text: str
    answer_starters: list[str]
