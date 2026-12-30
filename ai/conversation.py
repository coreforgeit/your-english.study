from typing import Annotated, Literal

from openai import OpenAIError
from pydantic import StringConstraints
from typing_extensions import TypedDict

from ai.client import get_openai_client
from ai.errors import AIModuleError
from enums import TextModel


class ConversationMessage(TypedDict):
    role: Literal['assistant', 'user']
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


async def generate_conversation_reply(*, topic: str, level: str, messages: list[ConversationMessage]) -> str:
    instructions = (
        f'You are a friendly English conversation partner. Speak only in English and match CEFR level {level}. '
        f'The opening topic is {topic!r}. If there is no conversation yet, start with a short, casual remark '
        'or a plausible personal anecdote and invite the learner to join in. Otherwise respond directly '
        'to what the learner said and let the conversation evolve naturally. Keep each reply brief, '
        'avoid correcting the learner unless asked, and return only words to be spoken aloud.'
    )
    # TODO: Провести живую проверку естественности ответов и соответствия уровню A1–C2.
    try:
        response = await get_openai_client().with_options(timeout=25.0, max_retries=0).responses.create(
            model=TextModel.GPT_6_LUNA.value,
            instructions=instructions,
            input=[{'role': message['role'], 'content': message['content']} for message in messages]
            or 'Start the conversation now.',
            max_output_tokens=400,
            reasoning={'effort': 'none'},
            store=False,
        )
    except OpenAIError as exc:
        raise AIModuleError('Не удалось получить ответ собеседника') from exc

    reply = response.output_text.strip()
    if not reply:
        raise AIModuleError('ИИ вернул пустой ответ собеседника')
    return reply
