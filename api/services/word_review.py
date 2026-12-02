from sqlalchemy import select, update
from taskiq.exceptions import SendTaskError

from api.schemas.vocabulary import WordReviewRequest
from db.models import WordEn
from db.session import async_session_factory
from enums import WordStatus
from task_queue.tasks import review_word


class WordReviewPendingError(ValueError):
    pass


async def enqueue_word_review(word_id: int) -> None:
    if word_id <= 0:
        raise ValueError('Некорректный ID слова')

    async with async_session_factory() as session:
        # Lock only the word row, without loading its related collections.
        previous_status = await session.scalar(
            select(WordEn.status).where(WordEn.id == word_id).with_for_update(),
        )
        if previous_status is None:
            raise LookupError('Слово не найдено')
        if previous_status == WordStatus.CHECKING:
            raise WordReviewPendingError('Слово уже ожидает проверки')

        await session.execute(
            update(WordEn).where(WordEn.id == word_id).values(status=WordStatus.CHECKING),
        )
        # Persist before publishing: a fast worker must not have its completed
        # result overwritten by a later commit of the checking status.
        await session.commit()
        try:
            await review_word.kiq(
                word_id=word_id,
                model=WordReviewRequest().model.value,
                session_id=None,
            )
        except SendTaskError:
            # Do not overwrite a completed worker result after an ambiguous
            # publish failure (the broker may already have accepted the task).
            await session.execute(
                update(WordEn)
                .where(WordEn.id == word_id, WordEn.status == WordStatus.CHECKING)
                .values(status=previous_status),
            )
            await session.commit()
            raise
