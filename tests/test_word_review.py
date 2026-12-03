import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from api.services.word_review import enqueue_word_review
from enums import TextModel, WordStatus


class WordReviewRequestTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.scalar = AsyncMock(return_value=WordStatus.ALLOWED)
        self.session.execute = AsyncMock()
        self.session.commit = AsyncMock()
        factory = MagicMock()
        factory.return_value.__aenter__ = AsyncMock(return_value=self.session)
        factory.return_value.__aexit__ = AsyncMock(return_value=False)
        factory_patch = patch('api.services.word_review.async_session_factory', factory)
        factory_patch.start()
        self.addCleanup(factory_patch.stop)
        send_patch = patch('api.services.word_review.review_word.kiq', new_callable=AsyncMock)
        self.send = send_patch.start()
        self.addCleanup(send_patch.stop)

    async def test_commits_checking_before_sending_existing_task(self) -> None:
        async def send_task(**kwargs):
            self.session.commit.assert_awaited_once()

        self.send.side_effect = send_task
        await enqueue_word_review(17)

        self.send.assert_awaited_once_with(
            word_id=17, model=TextModel.GPT_6_LUNA.value, session_id=None,
        )
        lock_query = self.session.scalar.await_args.args[0]
        self.assertIn('FOR UPDATE', str(lock_query.compile(dialect=postgresql.dialect())))
        update_query = self.session.execute.await_args.args[0]
        self.assertEqual(update_query.compile().params['status'], WordStatus.CHECKING)

    async def test_missing_word_does_not_publish(self) -> None:
        self.session.scalar.return_value = None
        with self.assertRaises(LookupError):
            await enqueue_word_review(17)
        self.send.assert_not_awaited()
        self.session.commit.assert_not_awaited()

    async def test_checking_word_can_be_enqueued_again(self) -> None:
        self.session.scalar.return_value = WordStatus.CHECKING
        await enqueue_word_review(17)
        await enqueue_word_review(17)
        self.assertEqual(self.send.await_count, 2)
        for call in self.send.await_args_list:
            self.assertEqual(call.kwargs, {
                'word_id': 17, 'model': TextModel.GPT_6_LUNA.value, 'session_id': None,
            })

    async def test_publish_failure_restores_previous_status_conditionally(self) -> None:
        self.session.scalar.return_value = WordStatus.FORBIDDEN
        self.send.side_effect = SendTaskError()
        with self.assertRaises(SendTaskError):
            await enqueue_word_review(17)
        self.assertEqual(self.session.commit.await_count, 2)
        restore = self.session.execute.await_args.args[0]
        compiled = restore.compile()
        self.assertEqual(compiled.params['status'], WordStatus.FORBIDDEN)
        self.assertIn(WordStatus.CHECKING, compiled.params.values())
        self.assertIn('words_en.status =', str(compiled))

    async def test_failed_commit_does_not_publish(self) -> None:
        self.session.commit.side_effect = SQLAlchemyError('test failure')
        with self.assertRaises(SQLAlchemyError):
            await enqueue_word_review(17)
        self.send.assert_not_awaited()

    async def test_invalid_word_id_does_not_publish(self) -> None:
        for word_id in (0, -1):
            with self.subTest(word_id=word_id), self.assertRaises(ValueError):
                await enqueue_word_review(word_id)
        self.send.assert_not_awaited()
        self.session.scalar.assert_not_awaited()
