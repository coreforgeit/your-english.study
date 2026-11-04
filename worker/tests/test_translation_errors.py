import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from enums import TranslationErrorType
from services.translation_answer import TranslationCorrection
from task_queue.contracts import RecordTranslationErrorsTask
from worker.translation.error_service import TranslationErrorService
from worker.translation.tasks import record_translation_errors


def make_payload() -> RecordTranslationErrorsTask:
    return RecordTranslationErrorsTask(
        answer_id=uuid4(), user_id=42, text_id=7,
        errors=[{
            'original': 'I comparing', 'corrected': 'I am comparing',
            'comment': 'Нужен вспомогательный глагол am.', 'error_type': 'present_continuous',
        }],
    )


class TranslationErrorServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_inserts_all_errors_atomically_with_delivery_deduplication(self) -> None:
        session = MagicMock(spec=AsyncSession)
        session.execute = AsyncMock()
        payload = make_payload()
        payload.errors.append(TranslationCorrection(
            original='prices', corrected='the prices',
            comment='Для конкретных цен нужен артикль the.',
            error_type=TranslationErrorType.ARTICLES,
        ))
        for _ in range(2):
            await TranslationErrorService(session).record(payload)
        statement = session.execute.await_args.args[0]
        compiled = statement.compile()
        self.assertIn('ON CONFLICT (answer_id, error_index) DO NOTHING', str(compiled))
        self.assertEqual(compiled.params['answer_id_m0'], payload.answer_id)
        self.assertEqual(compiled.params['user_id_m0'], 42)
        self.assertEqual(compiled.params['text_id_m0'], 7)
        self.assertEqual(compiled.params['error_index_m0'], 0)
        self.assertEqual(compiled.params['error_type_m0'], 'present_continuous')
        self.assertEqual(compiled.params['answer_id_m1'], payload.answer_id)
        self.assertEqual(compiled.params['error_index_m1'], 1)
        self.assertEqual(compiled.params['error_type_m1'], 'articles')


class TranslationErrorTaskTest(unittest.IsolatedAsyncioTestCase):
    async def test_validates_untrusted_queue_payload_before_database_access(self) -> None:
        for replacement in ({'user_id': -1}, {'answer_id': 'invalid'}, {'errors': []}):
            with (
                self.subTest(replacement=replacement),
                patch('worker.translation.tasks.async_session_factory') as factory,
                self.assertRaises(ValidationError),
            ):
                await record_translation_errors.original_func(payload=make_payload().model_dump(mode='json') | replacement)
            factory.assert_not_called()

    async def test_commit_or_rollback_finishes_before_task_returns(self) -> None:
        for fails in (False, True):
            with self.subTest(fails=fails):
                session = MagicMock(spec=AsyncSession)
                transaction = MagicMock()
                transaction.__aenter__ = AsyncMock()
                transaction.__aexit__ = AsyncMock(return_value=False)
                session.begin.return_value = transaction
                context = MagicMock()
                context.__aenter__ = AsyncMock(return_value=session)
                context.__aexit__ = AsyncMock(return_value=False)
                payload = make_payload()
                with (
                    patch('worker.translation.tasks.async_session_factory', return_value=context),
                    patch('worker.translation.tasks.TranslationErrorService.record', new_callable=AsyncMock,
                          side_effect=RuntimeError('database unavailable') if fails else None) as record,
                ):
                    if fails:
                        with self.assertRaises(RuntimeError):
                            await record_translation_errors.original_func(payload=payload.model_dump(mode='json'))
                    else:
                        await record_translation_errors.original_func(payload=payload.model_dump(mode='json'))
                record.assert_awaited_once_with(payload)
                transaction.__aexit__.assert_awaited_once()
                self.assertIs(transaction.__aexit__.await_args.args[0], RuntimeError if fails else None)
