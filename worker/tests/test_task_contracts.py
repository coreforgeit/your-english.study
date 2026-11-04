import unittest

from task_queue.tasks import (
    check_new_words_milestone_notification as milestone_notification_message,
    record_learned_word as record_learned_word_message,
    record_translated_word as record_translated_word_message,
    record_translation_text_view as record_translation_text_view_message,
    record_translation_errors as record_translation_errors_message,
    record_word_repetition as record_word_repetition_message,
    review_word as review_word_message,
    save_text_model_usage as save_text_model_usage_message,
    send_daily_word_learning_reminder as reminder_message,
    send_word_status_changed_notification as status_notification_message,
)
from worker.broker import broker
from worker.tasks import (
    check_new_words_milestone_notification,
    record_learned_word,
    record_translation_text_view,
    record_translation_errors,
    record_word_repetition,
    review_word,
    save_text_model_usage,
    send_daily_word_learning_reminder,
    send_word_status_changed_notification,
)


class WorkerTaskContractTest(unittest.TestCase):
    def test_rabbit_messages_match_registered_worker_tasks(self) -> None:
        task_pairs = (
            (
                milestone_notification_message,
                check_new_words_milestone_notification,
            ),
            (reminder_message, send_daily_word_learning_reminder),
            (record_word_repetition_message, record_word_repetition),
            (record_learned_word_message, record_learned_word),
            (record_translated_word_message, record_learned_word),
            (record_translation_text_view_message, record_translation_text_view),
            (record_translation_errors_message, record_translation_errors),
            (review_word_message, review_word),
            (save_text_model_usage_message, save_text_model_usage),
            (
                status_notification_message,
                send_word_status_changed_notification,
            ),
        )

        for message, worker_task in task_pairs:
            with self.subTest(task_name=message.task_name):
                self.assertEqual(message.task_name, worker_task.task_name)
                self.assertIs(broker.find_task(message.task_name), worker_task)
