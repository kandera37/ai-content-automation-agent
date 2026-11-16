# Подтверждения и пределы проверки

| Возможность | Как проверено | Что не проверено |
|---|---|---|
| Ingest / формат / identity | Реальный локальный запуск + SQLite tests | Реальные каналы не подключались |
| LLM request / envelope / schema | Mock HTTP на границе requests, строгий существующий validator | Настоящая модель и платный API не вызывались |
| Параллельность | Fake HTTP, до 3 активных calls, отдельные результаты | Latency/нагрузка реального провайдера |
| Ошибки / retry=0 | HTTP 503, malformed envelope, invalid JSON, stale processing | Все возможные провайдерские сбои |
| Clone | Настоящее сохранение v2 и метаданных; без нового fixture call | Семантическая точность для произвольного корпуса |
| Persistent pause / heartbeat | Реальные SQLite writes во время mock-запросов | Длительный серверный soak-test |
| Restart | Повторный demo-run: новые calls=0, analyses/errors не удваиваются | Автоматическое восстановление потерянного HTTP-ответа не обещается |
| Cleanup | Тестовые часы/статусы, связи, искусственный rollback | Рабочая БД и расписание сервера не затрагивались |
| Telegram | Owner access, регистрация handlers/JobQueue, чтение команд с fake message | getMe/polling/sendMessage настоящего бота не выполнялись |
| Delivery | Настоящий локальный outbox.json и HTML из сохранённых analyses | Внешняя рассылка не выполнялась |
| Linux/systemd | CI на Linux, шаблоны и инструкция | Установка на отдельный VPS не выполнялась |

## Эталонный синтетический запуск

`python main.py demo`: 9 входных сообщений, 8 уникальных identities. 6 fixture HTTP-вызовов: 4 валидных анализа, 1 HTTP 503 и 1 invalid-model JSON. Ещё 1 запись получает clone, 1 — outdated без AI. Итого analyses=5, errors=2, outdated=1. Сеть заблокирована; значения fixture не выдаются за работу реальной модели.

Повторная команда с тем же output: новые identities=0, calls=0, состояние сохранено. Локальные файлы получателя пересобираются из сохранённой БД без повторного внешнего действия.

`examples/sample-run.json`, `examples/outbox.json` и `examples/error-summary.json` получены запуском, а не написаны вручную. `examples/llm-fixtures.json` — явно отдельные заранее заданные тестовые ответы. Изображение report — снимок HTML-отчёта этого запуска; архитектура и обложка — объясняющие схемы, а не фиктивный GUI.
