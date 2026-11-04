from sqlalchemy.dialects import postgresql as psql
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import TranslationAnswerError
from task_queue.contracts import RecordTranslationErrorsTask


class TranslationErrorService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(self, payload: RecordTranslationErrorsTask) -> None:
        await self.session.execute(
            psql.insert(TranslationAnswerError)
            .values([
                {
                    'answer_id': payload.answer_id,
                    'user_id': payload.user_id,
                    'text_id': payload.text_id,
                    'error_index': index,
                    **error.model_dump(),
                }
                for index, error in enumerate(payload.errors)
            ])
            .on_conflict_do_nothing(
                index_elements=[TranslationAnswerError.answer_id, TranslationAnswerError.error_index],
            ),
        )
