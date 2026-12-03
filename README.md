# AI Content Automation Agent

## English overview

I built this Python tool to help an editor turn incoming Telegram or JSONL items into structured briefs. It automates the manual transfer and initial sorting of incoming material.

My work on the project covers input deduplication, a SQLite processing queue, LLM output validation, and error handling. A reviewer can inspect the resulting briefs and failures separately.

The reproducible demo processed 8 unique synthetic items using fixture responses. It saved 5 results, recorded 2 failures, and skipped 1 expired item. Replaying the same input added zero records and made zero new calls to the fixture adapter. Editor time savings have not been measured.

See the [sample report](examples/report.html) and [run summary](examples/sample-run.json). The [n8n campaign workflow](docs/n8n-campaign-demo.md) is a separate practice project focused on webhooks and recovery.

**ИИ-агент автоматического сбора и обработки контента:** принимает записи, ведёт очередь в SQLite, оценивает материалы через совместимый LLM API и передаёт структурированный результат редактору.

![AI Content Automation Agent](docs/images/cover-wide.png)

Вместо ручного переноса и сортировки входящих материалов — повторяемый процесс с сохранением состояния, проверкой результата модели, контролем ошибок и управлением через Telegram. Самостоятельной публикации в соцсетях и генерации видео здесь нет.

**Python 3.12 · asyncio · SQLite / aiosqlite · requests · Telethon · python-telegram-bot · Pillow · systemd**

## Что реализовано

- Вход из локального JSONL или настроенных владельцем Telegram-источников. Проверка типов, даты, длины текста; уникальная пара `source + message_id`.
- SQLite-очередь: `pending → processing → analyzed / error`, атомарный claim и до **3 параллельных HTTP-запросов** в одном worker. Запись результатов последовательная.
- Структурированный `analysis_v2`: краткое содержание, обоснование, ключевой момент, уверенность и числовые оценки. Строгие типы, диапазоны и соответствие verdict/strength; без автоматического исправления ответа.
- Повторное использование сохранённого анализа для похожей темы. Это эвристическая кластеризация по токенам и сущностям, не векторная БД.
- Отдельные ошибки транспорта, provider envelope и модельного JSON; ограниченное очищенное диагностическое тело. Автоматический retry выключен.
- Persistent pause, heartbeat во время долгого AI-ожидания, отсечение устаревшей очереди, транзакционная retention-очистка со связями.
- Интерфейс владельца: просмотр карточек и ошибок, очередь, состояние компонентов, источники, график дня, пауза/возобновление. Текстовый черновик — отдельное явное действие, не публикация.
- Локальный JSON/HTML-получатель для демонстрации без аккаунтов; Telegram Bot API — отдельная подключаемая интеграция.

## Подлинный результат запуска

![HTML-отчёт, сформированный программой](docs/images/report.jpg)

Программа получила **8 уникальных синтетических записей**: 5 результатов сохранено (включая 1 clone), 2 ошибки изолированы, 1 запись переведена в `outdated` без AI. Повторная доставка той же identity не создала запись. Все значения взяты из настоящего локального запуска; вручную результаты не менялись.

[Отчёт HTML](examples/report.html) · [Сводка запуска](examples/sample-run.json) · [Получатель JSON](examples/outbox.json) · [Ошибки](examples/error-summary.json)

**Граница проверки:** публичный пример использует синтетические входы и явно обозначенный fixture вместо LLM HTTP-ответа. Это не live-анализ модели. Настоящие claim, validation, clone, SQLite writes и local delivery работают без подмены. Доступ к рабочим источникам не требуется.

## Архитектура

![Поток обработки и сохранение состояния](docs/images/architecture.png)

```mermaid
flowchart LR
  J[JSONL] --> I[Валидация входа]
  T[Telegram / Telethon] --> I
  I --> Q[SQLite pending + dedup identity]
  Q --> C[Atomic claim: максимум 3]
  C --> K{Есть анализ темы?}
  K -->|да| D[Clone без AI]
  K -->|нет| L[LLM HTTP API]
  L --> V[Строгий JSON validator]
  V --> A[analyses]
  V --> E[errors + статус error]
  D --> A
  A --> O[Локальный отчёт / интерфейс владельца]
```

`telegram_watcher.py` отвечает за ingestion; `analyzer.py` — claim, LLM, validation и lifecycle; `memory.py` — кластеризацию; `worker.py` — циклы и cleanup; `bot.py` — интерфейс владельца; `db.py` — схему и состояние. Подробности: [технический аудит](docs/AUDIT.md).

## Быстрый запуск без ключей

```bash
python -m venv .venv
# Linux/macOS:
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py demo
```

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py demo
```

Откройте `demo-output/report.html`. Рядом появятся локальная тестовая SQLite, `summary.json` и `outbox.json`. Эти runtime-файлы исключены из Git. Повторите ту же команду: сохранённые analyzed/error/outdated не отправляются заново, fixture calls будут **0**. Новый каталог `--output demo-output/another-run` создаёт независимый запуск.

Режим demo блокирует сетевые соединения даже при случайно заданных переменных окружения. Fixture-оценки заданы в `examples/llm-fixtures.json`; это тестовые ответы, не результаты настоящей нейросети. Он не измеряет скорость внешнего AI API.

## Собственный JSONL

```json
{"source":"example_a","message_id":1,"text":"Достаточно подробная самостоятельная запись для обработки.","published_at":"2026-01-01T12:00:00+00:00","source_label":"Пример A"}
```

```bash
python main.py init
python main.py ingest my-input.jsonl
python main.py status
```

По умолчанию создаётся новая `.runtime/agent.sqlite3`, worker paused. Дата в примере — заполнитель: для обычной AI-обработки нужна актуальная публикация не старше 24 часов. Отдельного historical bypass в публичной версии нет.

## Настройка своих интеграций

Скопируйте `.env.example` в `.env` **только локально**. Для LLM задайте собственные `OPENAI_BASE_URL` (с одним `/v1`), `OPENAI_API_KEY` и `MODEL_NAME`. Клиент добавляет `/chat/completions`, использует Bearer, timeout **(15, 300)** и **retry=0**. Совместимость с конкретным провайдером нужно проверять отдельно на своём тестовом доступе.

Сеть включается только двумя явными настройками: `APP_MODE=connected` и `ALLOW_NETWORK=1`. Никаких ключей, адресов рабочих сервисов или источников владельца в репозитории нет. Не добавляйте собственные ключи в Git.

```bash
python main.py analyze   # один ручной проход, может расходовать ваш API-баланс
python main.py worker    # постоянный процесс; уважает persistent pause
python main.py watch     # только ваши источники и отдельная разрешённая session
python main.py bot       # только ваш тестовый бот и положительный owner ID
```

`analyze` — явная разовая операция и может обработать одну волну даже при pause; обычный worker начинает работу только после `/worker_on`. Подключение watcher требует уже авторизованной отдельной session: программа не выполняет повторную авторизацию аккаунта сама. Telethon session — секрет, храните вне Git.

Команды владельца: `/health`, `/queue`, `/sources`, `/today`, `/worker_status`, `/worker_off`, `/worker_on`, `/errors`, `/error <id>`, `/next`, `/show <id>`, `/picked`, `/trash`, `/digestnow`, `/help`. Существуют кнопки отбора и подготовки текстового черновика; они не публикуют контент. Дневной дайджест регистрируется на **23:30** в `APP_TIMEZONE` (по умолчанию UTC).

## Состояние, повторы и retention

Успешный анализ и ошибки сохраняются в SQLite. Ошибка не превращается в пустой «успех», а незавершённый запрос после рестарта не отправляется повторно автоматически: спустя 15 минут запись становится `stale_processing`, потому что результат/списание могут быть неизвестны. Это защита от повторного расхода, не гарантия exactly-once доставки внешним сервисом.

Pending старше 24 часов становится `outdated` без AI. Cleanup удаляет `trash` старше 24 часов, `outdated` и covered/done старше 72 часов; error/pending/processing защищены. Связи удаляются в транзакции, best-post кластера пересчитывается; записи с errors сохраняются. JSONL identity и тематический clone — разные механизмы.

## Тестирование и серверный запуск

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
python scripts/check_public_tree.py
```

Локальный Windows-run: **124 теста**. Проверяются границы схемы, mock HTTP/envelope ошибки, дедупликация, параллельный claim, pause во время запросов, heartbeat, рестарт, cleanup rollback, owner access и команды бота. В тестах внешняя сеть заблокирована. [Матрица подтверждений](docs/VALIDATION.md) отделяет это от live API-проверки.

CI запускает тесты на Ubuntu и Windows с Python 3.12 без secrets. Для отдельной тестовой Linux-машины подготовлены [инструкция и systemd-шаблоны](docs/DEPLOYMENT.md). Эти шаблоны не разворачивались на действующем сервере в рамках подготовки портфолио.

## Ограничения

- Нет автопубликации в соцсети, генерации видео, универсального web crawler, Redis/Celery или Docker. Не заявляются неподтверждённые интеграции.
- Кластеризация эвристическая и может ошибаться; решение редактора остаётся обязательным. Числовые оценки не являются объективной метрикой качества.
- Контекст до 4000 символов; оценки `news_strength`, `absurdity`, `field_significance` сохранены как имена совместимой схемы и применяются к любому контенту.
- SQLite подходит одному VPS и умеренной нагрузке; системного распределённого rate limiter нет. Рекомендуется один worker process.
- Для live API/Telegram нужны ваши доступы и отдельная проверка лимитов, доступности и правил источников. Здесь такая проверка не выполнялась.

## Безопасность и авторство

Публичная производная сохраняет ядро существующего приложения; это не выгрузка сервера. Конфигурации, базы, сессии, реальные материалы, источники и старая история не опубликованы. [Политика безопасности](SECURITY.md) · [Аудит](docs/AUDIT.md).

Собственный проект Семёна Малькевича. [GitHub](https://github.com/kandera37) · [Карточка проекта на FL.ru](https://www.fl.ru/user/semenmalckivich/portfolio/8116960/) · [Портфолио](https://www.fl.ru/users/semenmalckivich/portfolio/).
Открытая лицензия автоматически не назначена; условия дальнейшего использования согласуются с автором.
