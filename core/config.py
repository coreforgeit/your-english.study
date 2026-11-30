from urllib.parse import quote

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    debug: bool = False
    db_name: str
    db_user: str
    db_password: str
    db_host: str = 'db'
    db_port: int = 5432
    redis_host: str = 'redis'
    redis_port: int = 6379
    redis_db: int = 0
    rabbitmq_host: str = 'rabbitmq'
    rabbitmq_port: int = 5672
    rabbitmq_user: str = 'english'
    rabbitmq_password: str = 'change_me'
    bot_token: str = ''
    # bot_token_test: str = ''
    api_host: str = '0.0.0.0'
    api_port: int = 8000
    admin_username: str = 'admin'
    admin_password: SecretStr = SecretStr('')
    admin_session_secret: SecretStr = SecretStr('')
    site_url: str = 'https://your-english.study'
    www_url: str = 'https://www.your-english.study'
    app_url: str = 'https://app.your-english.study'
    api_url: str = 'https://api.your-english.study'
    media_url: str = 'https://media.your-english.study'
    s3_dev_url: str = 'https://pub-ede6acbb2362440ab69f18300a55c221.r2.dev'
    s3_endpoint_url: str = ''
    s3_bucket: str = ''
    s3_region: str = 'auto'
    s3_access_key_id: SecretStr = SecretStr('')
    s3_secret_access_key: SecretStr = SecretStr('')
    log_level: str = 'INFO'
    vocabulary_repetition_intervals: list[int] = Field(
        default_factory=lambda: [0, 1, 3, 7, 14],
    )
    vocabulary_learning_grade_offset: int = Field(default=1, ge=0)
    open_ai_api_key: str = ''

    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        extra='ignore',
    )

    @property
    def async_database_url(self) -> str:
        return (
            f'postgresql+asyncpg://{self.db_user}:{self.db_password}'
            f'@{self.db_host}:{self.db_port}/{self.db_name}'
        )

    @property
    def redis_url(self) -> str:
        return f'redis://{self.redis_host}:{self.redis_port}/{self.redis_db}'

    @property
    def rabbitmq_url(self) -> str:
        return (
            f'amqp://{quote(self.rabbitmq_user, safe="")}:'
            f'{quote(self.rabbitmq_password, safe="")}'
            f'@{self.rabbitmq_host}:{self.rabbitmq_port}/'
        )

    @property
    def cors_origins(self) -> list[str]:
        return [
            'http://localhost:5173',
            'http://127.0.0.1:5173',
            self.site_url,
            self.www_url,
            self.app_url,
        ]


settings = Settings()
