from typing import Annotated, Literal

from openai import OpenAIError
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from typing_extensions import TypedDict

from ai.client import get_openai_client
from ai.errors import AIModuleError
from enums import TextModel


SpokenText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
AnswerStarter = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ConversationMessage(TypedDict):
    role: Literal['assistant', 'user']
    content: SpokenText


class ConversationReply(BaseModel):
    text: SpokenText
    answer_starters: list[AnswerStarter] = Field(min_length=1, max_length=3)


async def generate_conversation_reply(
    *, topic: str, level: str, messages: list[ConversationMessage],
) -> ConversationReply:
    instructions = (
        f'You are a friendly English conversation partner. Speak only in English and match CEFR level {level}. '
        f'The opening topic is {topic!r}. If there is no conversation yet, start with a short, casual remark '
        'or a plausible personal anecdote and invite the learner to join in. Otherwise respond directly '
        'to what the learner said and let the conversation evolve naturally. Keep each reply brief, '
        'and avoid correcting the learner unless asked. Put only the spoken reply in text. '
        'In answer_starters, give three different short ways the learner could start answering that reply, '
        'in English at the same CEFR level. Use incomplete phrases like "Last weekend I went to…" '
        'that invite the learner to add their own details. Do not put these examples in the spoken reply.'
    )
    # TODO: Провести живую проверку естественности ответов и соответствия уровню A1–C2.
    try:
        response = await get_openai_client().with_options(timeout=25.0, max_retries=0).responses.parse(
            model=TextModel.GPT_6_LUNA.value,
            instructions=instructions,
            input=[{'role': message['role'], 'content': message['content']} for message in messages]
            or 'Start the conversation now.',
            text_format=ConversationReply,
            max_output_tokens=600,
            reasoning={'effort': 'none'},
            store=False,
        )
    except (OpenAIError, ValidationError) as exc:
        raise AIModuleError('Не удалось получить ответ собеседника') from exc

    reply = response.output_parsed
    if reply is None:
        raise AIModuleError('ИИ вернул пустой ответ собеседника')
    return reply
