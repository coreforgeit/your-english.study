import asyncio
import logging

from db.session import async_session_factory
from enums import WorkerTaskName
from task_queue.contracts import RecordTranslationErrorsTask, TranslationTextViewedTask
from worker.broker import broker
from worker.translation.error_service import TranslationErrorService
from worker.translation.service import TranslationProcessingService


logger = logging.getLogger(__name__)


@broker.task(
    task_name=WorkerTaskName.RECORD_TRANSLATION_ERRORS.value,
    retry_on_error=True,
    max_retries=3,
)
async def record_translation_errors(*, payload: dict[str, object]) -> None:
    task = RecordTranslationErrorsTask.model_validate(payload)
    async with async_session_factory() as session:
        try:
            async with session.begin():
                await TranslationErrorService(session).record(task)
        except Exception as exc:
            # The transaction rolls back before the broker retries this payload.
            logger.error(
                f'Не удалось сохранить ошибки перевода: '
                f'answer_id={task.answer_id} тип_ошибки={type(exc).__name__}',
            )
            raise
    logger.info(f'Ошибки перевода сохранены: answer_id={task.answer_id} количество={len(task.errors)}')


@broker.task(
    task_name=WorkerTaskName.RECORD_TRANSLATION_TEXT_VIEW.value,
    retry_on_error=True,
    max_retries=3,
)
async def record_translation_text_view(
    *,
    user_id: int,
    text_id: int,
    session_id: str,
    shown_at: str | None = None,
) -> None:
    payload = TranslationTextViewedTask(
        user_id=user_id,
        text_id=text_id,
        session_id=session_id,
        shown_at=shown_at,
    )
    async with async_session_factory() as session:
        service = TranslationProcessingService(session)
        try:
            async with session.begin():
                content = await service.record_view(payload)
            # Persist each word before its slow review. A retry resumes missing
            # work without resetting existing dictionary progress or views.
            for hint in content.hints:
                async with session.begin():
                    word_id = await service.add_hint(hint=hint, payload=payload)
                if word_id is not None:
                    async with asyncio.timeout(300):
                        async with session.begin():
                            await service.review_hint(word_id, payload.session_id)
                        # Persist review separately; only expose the word in the
                        # user's dictionary once its audio is safely stored.
                        async with session.begin():
                            await service.complete_hint(word_id, payload)
        except Exception as exc:
            # Transaction contexts roll back before the failure reaches the broker.
            logger.error(
                f'Не удалось обработать текст для перевода: '
                f'text_id={text_id} тип_ошибки={type(exc).__name__}',
            )
            raise
    logger.info(f'Текст для перевода обработан: text_id={text_id}')
