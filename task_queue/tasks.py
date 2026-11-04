from taskiq.kicker import AsyncKicker

from enums import WorkerTaskName
from task_queue.broker import broker


record_translation_errors = AsyncKicker(
    WorkerTaskName.RECORD_TRANSLATION_ERRORS,
    broker,
    {'retry_on_error': True, 'max_retries': 3},
)


record_translation_text_view = AsyncKicker(
    WorkerTaskName.RECORD_TRANSLATION_TEXT_VIEW,
    broker,
    {'retry_on_error': True, 'max_retries': 3},
)


check_new_words_milestone_notification = AsyncKicker(
    WorkerTaskName.CHECK_NEW_WORDS_MILESTONE_NOTIFICATION,
    broker,
    {},
)
send_daily_word_learning_reminder = AsyncKicker(
    WorkerTaskName.DAILY_WORD_LEARNING_REMINDER,
    broker,
    {},
)
record_word_repetition = AsyncKicker(
    WorkerTaskName.RECORD_WORD_REPETITION,
    broker,
    {},
)
record_learned_word = AsyncKicker(
    WorkerTaskName.RECORD_LEARNED_WORD,
    broker,
    {},
)
record_translated_word = AsyncKicker(
    WorkerTaskName.RECORD_LEARNED_WORD,
    broker,
    {'retry_on_error': True, 'max_retries': 3},
)
review_word = AsyncKicker(
    WorkerTaskName.REVIEW_WORD,
    broker,
    {},
)
save_text_model_usage = AsyncKicker(
    WorkerTaskName.SAVE_TEXT_MODEL_USAGE,
    broker,
    {},
)
send_word_status_changed_notification = AsyncKicker(
    WorkerTaskName.SEND_WORD_STATUS_CHANGED_NOTIFICATION,
    broker,
    {},
)
