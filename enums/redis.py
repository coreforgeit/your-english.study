from enum import StrEnum, unique


@unique
class RedisKey(StrEnum):
    WORD_TRANSLATION = 'word-translation'
    TRANSLATION_TEXT_CLAIM = 'translation-text-claim'
    TELEGRAM_SESSION = 'telegram-session'
    REPETITION_GOAL = 'repetition-goal'


@unique
class RedisChannel(StrEnum):
    USER_NOTIFICATIONS = 'user-notifications'
