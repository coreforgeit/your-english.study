# English Practice Bot

Telegram bot and mini app for repeating English vocabulary.

## Local Docker

Copy environment example:

```powershell
Copy-Item .env.example .env
```

Start services:

```powershell
docker compose -f docker/docker-compose.yml up --build
```

Services:

- API: `http://localhost:8000`
- Frontend: `http://localhost:5173`
- PostgreSQL: `localhost:5432`
- PgAdmin: `http://localhost:5050`
- Redis: `localhost:6379`
- RabbitMQ: `localhost:5672`
- RabbitMQ management UI: `http://localhost:15672`

The `POST /api/telegram-app/words/{word_id}/review` endpoint marks the word as `checking`
and sends the `test` task to RabbitMQ. Follow worker logs with:

```powershell
docker compose -f docker/docker-compose.yml logs -f worker
```

## Browser admin

The Starlette Admin interface is separate from the Telegram mini app. Open
`http://localhost:8000/admin/` locally or `https://api.your-english.study/admin/`
in a browser. It uses its own username/password login and session cookie.

The admin is always mounted. Configure `.env` before starting the API:

```dotenv
ADMIN_USERNAME=admin
ADMIN_PASSWORD=<your-long-unique-password>
ADMIN_SESSION_SECRET=<random-secret-at-least-32-characters>
```

Generate a session secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
For local HTTP, set `DEBUG=1`; with `DEBUG=0`, admin cookies require HTTPS.
Rebuild the API image after
installing the new dependencies and recreate the container after changing `.env`:

```powershell
docker compose -f docker/docker-compose.yml up -d --build api
```

For production, include these settings in the `APP_ENV` GitHub Actions secret.
The existing API reverse proxy already forwards `/admin/`; no new domain is needed.
Production Compose sets `FORWARDED_ALLOW_IPS=*` on the private API container so
Uvicorn accepts Caddy's `X-Forwarded-Proto` and generates HTTPS admin action,
inline-edit, and redirect URLs. The API port is not published to the host;
this trust setting relies on requests reaching the API through the trusted proxy.
After updating the production Compose file, recreate the API container to apply
the environment change; rebuilding the image is not required for this setting.
Missing credentials or a session secret of fewer than 32 characters prevents
the API from starting. `ADMIN_SESSION_SECRET` signs cookies to prevent tampering;
it is required over both HTTP and HTTPS. The session cookie's `Secure` flag
is controlled by `DEBUG`: enabled when false, disabled when true.

The Users table provides search, sorting, pagination, details, CSV/JSON export,
and editing of `full_name` and `username`. Telegram ID and timestamps are read-only.
Creation and import are disabled: registration initializes related
settings. With **Remember me**
checked, the signed session cookie persists for 30 days. Without it, the cookie
is a browser-session cookie and is removed when the browser clears session cookies
on exit. Both modes have a server-side signature lifetime of 30 days; changing
the credentials or session secret invalidates existing cookies. Browser session
restore settings may preserve session cookies across restarts. No database
migrations are needed.

All other model tables are available with search, sorting,
pagination, details, and CSV/JSON export: user settings and sessions, language
levels, English words, Russian translations, synonyms, learned words, repetition
answers, vocabulary errors, translation topics/texts/views/errors, and AI usage.
All foreign keys show a readable label and a link to the related record:
user names/usernames, English words, language levels, topic names, or short
translation-text previews. Search and sorting use the related labels;
CSV/JSON exports contain these labels as well. Optional links remain empty
when their foreign key is NULL. The additional view-only ORM relationships
do not change the database schema or require migrations.
Long text and JSON fields appear in details
and exports rather than the list. Creation and import are disabled.
All tables provide full edit forms for their data fields, including text, JSON,
statuses, and related records selected by their readable labels. IDs and creation/
update timestamps are excluded from editing. View-only ORM references are saved
by updating their foreign keys in the admin edit hook.

All tables support deleting individual rows and selected rows through the built-in
delete actions with confirmation. Existing database and ORM rules apply:
deleting a word also removes its translations, synonym links, and learning history;
deleting a user removes their related settings and history.

English words also have a **Проверить** row action in the list and details.
After confirmation, it marks the word as `checking` and publishes the existing
`review_word` task to RabbitMQ using the default `WordReviewRequest` model.
The worker runs the existing GPT review and persists pronunciation, translations,
language level, review flag/status, and synonyms. Refresh the page to see the result.
Words with status `checking` can be sent for review again to retry stuck tasks.
If publishing fails, the previous status is restored unless the worker has already
completed the review. RabbitMQ and the worker must be running.

In English words and learned words, `status` is editable directly in the list
using Starlette Admin's `inline_editable_fields`. Click the status cell, select
an enum value, and save; the row refreshes after a successful save. Use the full
edit form for other fields. Changing a status manually does not
enqueue a GPT review; use **Проверить** to run the review.

## Translation trainer

Text generation, answer checking, and vocabulary review use `gpt-6-luna` by default
with `reasoning.effort: "none"`. Speech and transcription use separate audio models.

`POST /api/telegram-app/translation/text` requires the Telegram session cookie and
accepts `{"language": "ru"}` or `{"language": "en"}` (the source text language).
It returns `{"data": {"id": 7, "text": "…",
"level": "B1", "language": "ru", "hints": [{"word": "battery",
"pronunciation": "/ˈbætəri/", "translation": "батарея"}]}}`.

The level comes from the session, then user settings; A1 is used if neither is set.
The prompt receives the source language and the opposite target language. Hint fields
always contain an English word, English IPA, and a Russian translation, in either direction.
The API randomly selects an active topic excluding the user's three most recently
shown distinct topics, across sessions and languages. It reuses unseen texts at the
exact level, source language, and selected topic. Otherwise, the API
generates and saves a new text. Redis claims prevent
repeat delivery while the worker records the view (claims expire after seven days).
For users with saved translation errors, each request randomly chooses one of their
five most frequent error types and generates a fresh text that practises the relevant
rule. The source text remains correct; the prompt asks for natural opportunities to
apply the rule during translation at the user's level. Stored texts have no rule
metadata, so they are reused only when no practice error is selected.
The top-five list is cached in Redis per user and session for the session's one-hour
inactivity timeout, refreshed when read. A new session loads a fresh list; an empty
history is not cached, allowing the first saved mistakes to be used immediately.
The public request/response format is unchanged, and no database migration is needed.
The worker reviews hint words first, obtains verified IPA and synonyms, and generates
MP3 audio with OpenAI (`gpt-4o-mini-tts`, voice `alloy`). Audio is uploaded to S3/R2
under `words/en/{word_id}.mp3`; existing OpenAI uploads are reused. Only then is the
word added to the user's dictionary, without resetting existing progress. Review or
upload failures are retried without adding an incomplete word to the dictionary.

`translation_topics` stores the English prompt topic in `name` and an `is_active`
flag (true by default). An empty catalog is initialized with ten everyday topics:
work, travel, meeting friends, shopping, cooking/eating out, health/sports,
home/family, hobbies, education, and urban/public transport. Existing catalogs and
disabled topics are preserved. New texts reference their topic via `topic_id`;
legacy texts retain NULL and are not selected for new topic-based exercises.
Recent deliveries are remembered immediately in Redis while view persistence runs
in the worker. Database history uses the actual show time, not the worker delivery
time. Requests for the same user are serialized, and failed deliveries release their
topic reservation. If no active topic remains outside recent history, the endpoint
returns 503 rather than repeating an excluded topic.

`POST /api/telegram-app/translation/answer` accepts multipart form fields `text_id`,
`source_text`, `language` (the original text's `ru` or `en`), and `audio_file` (up to 25 MiB).
The source text and language must match the stored text. The recording is transcribed
in the opposite language with instructions to preserve the learner's mistakes.
The current user's level is resolved in the same way as for text generation.
The response is `{"data": {"transcription": "Now I comparing prices.",
"corrected_text": "Now I am comparing prices.", "errors": [{"original": "I comparing",
"corrected": "I am comparing", "comment": "В Present Continuous нужен вспомогательный глагол am.",
"error_type": "present_continuous"}]}}`.
Corrections use the shared `TranslationErrorType` enum and Russian explanations in both
directions. Correct answers return an empty errors list. Errors are queued for atomic,
idempotent insertion into `translation_answer_errors`; repeated answers are separate attempts.
The API returns 503 if required error persistence cannot be queued.

`POST /api/telegram-app/translation/word` accepts `{"word": "battery", "language": "en"}`
or a Russian word/short fragment with `"language": "ru"`. The response is
`{"data": {"word": "battery", "translations": ["батарея", "аккумулятор"]}}`.
English input is looked up in `words_en.word`; Russian input is looked up in
`words_ru.word`, returning all linked English variants. Lookups ignore case and collapse
input whitespace. Translations are deduplicated across parts of speech. If no record exists,
the API translates with `gpt-6-luna` and saves English entries and their Russian translations.
Forbidden and manual-review entries are not returned or added to the user's dictionary.
The API commits new entries before dispatching the existing `record_learned_word` task for
each English word, including on cache hits. Dictionary additions preserve existing progress.
Persisted translations are cached in Redis per session, language, and normalized input for
`SESSION_TTL_SECONDS` (currently one hour, refreshed on access). Cache outages fall back to DB.

Before running, generate and apply an Alembic migration for `translation_texts`,
`translation_text_views`, `translation_answer_errors`, and the added
`translation_text_generation`, `translation_answer_check`, and `word_translation` values in the
`text_model_usages.scenario` check constraint. No migration is included.
Rebuild the worker to install `boto3`, and configure `S3_ENDPOINT_URL`, `S3_BUCKET`,
`S3_REGION`, `S3_ACCESS_KEY_ID`, and `S3_SECRET_ACCESS_KEY` as shown in `.env.example`.
`MEDIA_URL` must serve the bucket's object keys; the worker needs read and write access
to the audio objects. No frontend screen is included yet.

## Production Docker Deploy

GitHub Actions builds API, bot, and frontend images and pushes them to GitHub Container Registry.
The server only needs Docker, Docker Compose, and this deploy layout:

```text
/opt/english_practice_bot/
  .deploy.env
  docker/
    docker-compose.prod.yml
    Caddyfile
```

The workflow writes `.env` from the `APP_ENV` environment secret and `.deploy.env` with the image tags from the current commit.

Required GitHub Actions secrets:

- `DEPLOY_HOST`
- `DEPLOY_USER`
- `DEPLOY_SSH_KEY`
- `DEPLOY_PATH`, for example `/opt/english_practice_bot`
- `APP_ENV`, full production `.env` content
- `GHCR_USERNAME`
- `GHCR_TOKEN` with `read:packages`

Optional GitHub Actions secret:

- `DEPLOY_PORT`, defaults to `22`

Required GitHub Actions variables:

- `VITE_API_URL`, for example `https://api.your-english.study`
- `VITE_FRONTEND_URL`, for example `https://app.your-english.study`
