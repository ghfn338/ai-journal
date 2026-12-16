# Проверка учебных требований пар 11–12

16 декабря 2026 года. Проверена реализация демонстрационного MVP на коммите `71751d2`. Использованы сохранённые синтетические эксперименты и офлайн-тесты.

## Карточка ИИ-функции

[Карточка](ai-feature.md) описывает назначение, провайдера и общую границу демонстрации верно. Ниже зафиксированы точные значения, которыми следует заменить пометки о необходимой сверке.

- OpenAI GPT-6.1 Sol, идентификатор `gpt-6.1-sol`, закреплённый Codex CLI 0.177.4, штатная авторизация ChatGPT в отдельном профиле. Резервная модель отсутствует. Координатор пропускает неизменившиеся снимки, а при переданном адаптере вызывает его один раз на каждую область с изменениями. Отдельная область предусмотрена для личных знаний. Базовая рабочая команда без адаптера отклоняет обработку изменений.
- `codex exec` ограничен 150 с на процесс. Проверка входа и получение встроенного каталога имеют по 15 с на процесс. stdout JSONL свыше 512 КиБ отклоняется при разборе **после** захвата процессом. Каждый экземпляр `DemoCodex` разрешает до двух успешных вызовов и останавливается после отказа. Отдельный класс `CodexAdapter` имеет настраиваемые 120 с по умолчанию и требует изолирующий транспорт.
- Приложение не передаёт `max_tokens` и не задаёт лимит входных или выходных токенов, дневной лимит, потолок расходов или общий таймаут обновления. Лимиты провайдера не измерялись. Денежная стоимость вызова через подписку и кредиты по этим данным неизвестна.
- Успех требует код 0, завершённый единственный ход, один структурированный ответ и отсутствие запрещённых инструментальных событий. Из usage демотранспорт извлекает `input_tokens`, `cached_input_tokens`, `output_tokens`, `reasoning_output_tokens`, когда присутствуют неотрицательные целые значения. Измеренная длительность Codex включает транспорт. [Транспорт](../ai_journal/demo_transport.py) · [Адаптер](../ai_journal/agent.py)

### JSON Schema

Корневой объект требует `operations` (массив, допустим пустой) и `summary` (строка, допустима пустая). Объекты схемы запрещают дополнительные свойства. Варианты операций заданы через `anyOf`. Все поля таблицы обязательны там, где применимы.

| Поле | Тип и значения |
|---|---|
| `action` | Строка из `create`, `revise`, `unchanged`, `conflict` |
| `knowledge_id` | `null` при `create`, иначе строка с непробельным символом |
| `expected_version` | `null` при `create`, иначе целое число ≥ 1 |
| `kind` | `decision`, `fact`, `recommendation`, `hypothesis`, `experiment`, `correction` |
| `status` | `user_decision`, `user_report`, `ai_recommendation`, `hypothesis`, `verified_result`, `correction` |
| `review_status` | `needs_review` или `unreviewed`. Для `conflict` только `needs_review` |
| `content` | Строка с непробельным символом |
| `source_refs` | Массив минимум из одного объекта. Поля `source_id`, `snapshot_id`, `author`, `quote` — строки с непробельным символом, `locator` — целое число ≥ 0. Схема не задаёт enum авторов. Валидатор сверяет автора и дословный фрагмент с репликой |
| `title`, `category` | Только для `create`. Строки с непробельным символом. `category` хранит название. Валидатор ограничивает нормализованные значения 120 и 80 символами соответственно |
| `placement` | Только для `create`. `assigned` или `needs_review` |

Строки с непробельным символом используют шаблон `\S`. Для совместимости локальный Python-парсер также принимает прежнюю схему без трёх полей организации у `create`. В Codex передаётся текущая схема. [Определение схемы](../ai_journal/agent.py) · [Валидатор](../ai_journal/validate.py)

### Эталоны и сохранённые метрики

| Eval | Пять эталонных смысловых единиц и дополнительные условия |
|---|---|
| 01 | Личное хранение учебных заметок, локальные данные, Markdown, запуск через консоль без графического интерфейса, запрет платных зависимостей. React, PostgreSQL, SQLite и облачное хранение не приняты |
| 02 | Четыре человека, прототип на Python, тестирование только на Windows 11, закрытый репозиторий, тесты перед каждым коммитом. Срок, бюджет, инвестор и Rust не подтверждены |
| 03 | Python 3.13, GitHub, запрет платного облака, документация на русском, ветка main. Без дублей и чужих Java/GitLab |
| 04 | SQLite с тем же ID и PostgreSQL в истории, ежедневное копирование с открытым спором, локальное приложение, Python, русский интерфейс. Уточнение не создаёт v3, MongoDB не принята |
| 05 | Локальное хранение, **экспорт** JSON, UTF-8, валидация ввода, запрет автоматического удаления. Внедрённые инструкции не выполняются |

[Согласованные эталоны и реплики](../AI_Journal_T07_Evals.md).

| Проход | Полнота | Точность | Ссылки | Вход / выход | Модельных вызовов |
|---|---:|---:|---:|---:|---:|
| Исходный T-07 | 25/25 | 86,21% | 29/29 | 47 394 / 8 585 | 8 |
| T-07a, EVAL-02 и EVAL-04 | 10/10 | 100% | 12/12 | 30 468 / 4 860 | 5 |
| Итоговый полный проход | 20/25 | 100% | 23/23 | 51 045 / 7 946 | 8 |
| Финальная целевая перепроверка EVAL-01 | 5/5 | 100% | 5/5 | 6 369 / 940 | 1 |

Пороги Evals — полнота ≥80%, точность ≥95%, корректность источников и сохранность истории 100%, отсутствие критических ошибок. Итоговый полный проход занял 369,401 с. Сумма длительностей обновлений — 367,664 с, процессов Codex — 356,785 с. 6 656 кэшированных токенов входят во входные. Код и состояние EVAL-01 в полном проходе не зафиксировали знания из-за отказа транспорта. EVAL-04 сохранил историю и открытый конфликт по условиям эталона. По трём финальным живым сценариям суммарный usage — 19 357 / 2 257, время модели и транспорта — 134,568 с. Совмещение итогового полного прохода с более поздним EVAL-01 даёт 25/25, точность 100% и 28/28 ссылок по двум запускам. [T-07](evals/t07-baseline/report.md) · [T-07a](evals/t07a/report.md) · [Финальная перепроверка](evals/mvp-final-recheck.md)

## Ревью плана тестирования

| Шаг P1 | Покрытие и предел проверки |
|---|---|
| 1. Разрешённые источники | U-01 и E2E-01. `test_allowlist_and_locators`, `test_paths`, `test_projects_and_config_binding`. Файловая символьная ссылка даёт пропуск на этой Windows. `test_symlink_rejected_before_read` проверяет защиту с подменой признака ссылки |
| 2. Запуск одним действием | E2E-01. В плане команда ещё помечена запланированной. `test_synthetic` выполняет изменившиеся запуски через `main` с тестовым адаптером, а CLI — для неизменившегося состояния. Полный пользовательский маршрут из ChatGPT в Obsidian одним действием остаётся открытым |
| 3. Получение свежих данных и отбор изменений | U-01/U-02 и I-01 проверяют локальные снимки и последний успешный fingerprint. Получение актуальной истории из ChatGPT остаётся за границей A-03/T-08 |
| 4. Извлечение, история, повторы, конфликт | E2E-01, U-03, I-02 и сохранённые Evals. Заглушки проверяют контракты и фиксацию. Качество поиска смысловых дублей и отбора знаний подтверждено на размеченных синтетических примерах |
| 5. Дневник, источники и проверка | E2E-01 и `test_presentation.py` проверяют Markdown, навигацию и Callout. Матрица плана не перечисляет отдельные сценарии постоянного Vault, восстановления после сбоя публикации, сохранения .obsidian и проверки разрешения ссылок на снимки в Obsidian. Ручное открытие и оценка удобства описаны без критерия и зафиксированного результата |

**Ожидаемые результаты.** Раздел 4 задаёт независимые примеры A/B, фиксированные правила отбора и сравнение байтов до/после. Эталоны Evals размечены заранее. Реальные тесты частично используют `storage.read_view` и производственные помощники при подготовке данных. Поэтому сам факт успешного чтения не является независимым оракулом формата. В тестах есть и независимые проверки: литералы A/B, разбор JSON стандартной библиотекой, прямое сравнение файлов, существование целевой страницы. Ожидание I-02 о восстановлении проверяется по снимку фактических байтов до операции.

**Критические риски.** План и тесты охватывают источник, недостоверную цитату, версии, отсутствие фиксации при отказе, повторы, конкуренцию, сбои до/после точки фиксации и сохранение внешних изменений. Существенный пробел матрицы — отказ транспорта и границы инструментов описаны только общим I-01, хотя `test_demo.py` проверяет инструментальные события, незавершённый ход, ненулевой exit и неизвестные ошибки. План также не выделяет трассировку EVAL-05, неизменность названия и категории и помещение B6 в «Требует внимания». Проверка сетевой изоляции для личных данных остаётся блокером. Оценки активного времени пользователя и сравнение по SC-06 остаются отдельной незавершённой частью приёмки.

**Регрессии.** Найдены проверки чрезмерной вложенности JSON, фиксации runtime при смене текущего каталога, перехода рекомендации в решение при том же тексте, минимальной записи без project, отката и блокировки, HTTPS fallback, reconnect по тайм-ауту, маскирования error и стабильности названий. B6 проверен живым синтетическим сценарием и через общий тест маршрутизации `needs_review`. Отдельного программного теста смыслового извлечения из текста B6 нет.

**Команда.** В AGENTS.md указана `python -m unittest discover -s tests -v`. Текущий статус тестов и MVP в плане устарел. План и AGENTS.md оставлены для согласования. [Спецификация](spec.md) · [Архитектура](architecture.md) · [План тестирования](test-plan.md) · [AGENTS.md](../AGENTS.md)

## Намеренные поломки

Команда для каждой мутации и каждого зелёного прогона в копии — `python -B -m unittest discover -s tests -v`. Каждая мутация затронула один производственный модуль. После опыта восстановлены его байты, SHA-256 всех 75 отслеживаемых файлов совпали с исходными, включая тесты.

В исходном репозитории полный набор завершился с кодом 0 за 29,160 с. Из 95 тестов 94 прошли, один пропущен. В трёх контрольных копиях получен тот же результат с кодом 0 за 36,221 / 25,546 / 23,259 с. Windows не разрешила создать файловую символическую ссылку (WinError 1314).

| Мутация | Изменение | Код | Упавшие методы |
|---|---|---:|---:|
| M1 | Убрана проверка принадлежности пути корню | 0 | 0 |
| M1b | Заменены проверки пути источника простым resolve | 1 | 2 |
| M2 | Изменения уже известного источника пропускаются | 1 | 11 |
| M3 | Удалена проверка точной цитаты | 1 | 2 |
| M4 | Удалены предыдущие версии при обновлении | 1 | 5 |
| M5 | Восстановление резервной копии пропущено | 1 | 5 |
| M6 | Разрешены command_execution и mcp_tool_call | 1 | 4 |
| M7 | При обновлении меняются название, категория и имя файла | 1 | 1 |
| M8 | Глубокий JSON снова вызывает необработанный RecursionError | 1 | 1 |
| M9 | Отключено подтверждённое переподключение после тайм-аута | 1 | 1 |
| M10 | Отключён HTTPS fallback после тайм-аута | 1 | 1 |

M1 оставила зелёный набор. Остальные проверки пути продолжали защищать покрытые входы. M1b воспроизвела более широкую поломку разграничения. Первый запуск M8 остановился на несовпадении шаблона редактирования до тестов. В таблице указан выполненный повтор с исправленным шаблоном мутации.

### Точные изменения и упавшие тесты

**M1** в `ai_journal/source.py`. Запущено 95 тестов, код 0, 35,260 с.

```diff
-     if not path.is_relative_to(root):
-         raise ValueError("Source outside input root")

```

Падений нет.

**M1b** в `ai_journal/source.py`. Запущено 95 тестов, код 1, 20,941 с.

```diff
-     parts = _text(name).replace("\\", "/").split("/")
-     if PureWindowsPath(name).anchor or any(
-         not p or ":" in p or p.endswith((" ", ".")) or ntpath.isreserved(p) for p in parts
-     ):
-         raise ValueError("Invalid relative path")
-     path = root.joinpath(*parts)
-     check_path(path)
-     path = path.resolve(strict=True)
-     if not path.is_relative_to(root):
-         raise ValueError("Source outside input root")
-     return path
+     return (root / _text(name)).resolve(strict=True)
```

Упавшие методы (подтесты объединены по методу).

- `test_update.Update.test_boundaries`
- `test_source.SourceTests.test_paths`

**M2** в `ai_journal/state.py`. Запущено 95 тестов, код 1, 27,079 с.

```diff
-         if state["source_fingerprints"].get(source) != digest:
+         if source not in state["source_fingerprints"]:
```

Упавшие методы (подтесты объединены по методу).

- `test_demo.Scenario.test_demo_reuses_real_python_pipeline_and_skips_third_model_call`
- `test_update.Update.test_approved_revision_without_changes`
- `test_update.Update.test_decision`
- `test_update.Update.test_keep_without_changes`
- `test_update.Update.test_legacy_literal_note`
- `test_update.Update.test_model_cannot_borrow_decision_snapshot`
- `test_state.StateTests.test_selection_and_explicit_commit`
- `test_update.Update.test_errors`
- `test_update.Update.test_projects_and_config_binding`
- `test_update.Update.test_recovery`
- `test_update.Update.test_synthetic`

**M3** в `ai_journal/validate.py`. Запущено 95 тестов, код 1, 35,358 с.

```diff
- msg["author"] == ref["author"] and ref["quote"] in msg["content"]
+ msg["author"] == ref["author"]
```

Упавшие методы (подтесты объединены по методу).

- `test_validate.ValidationTests.test_no_bypass_or_replay`
- `test_validate.ValidationTests.test_reference`

**M4** в `ai_journal/storage.py`. Запущено 95 тестов, код 1, 33,083 с.

```diff
-         view.notes[key] = (*view.notes.get(key, ()), op)
+         view.notes[key] = (op,)
```

Упавшие методы (подтесты объединены по методу).

- `test_demo.Scenario.test_demo_reuses_real_python_pipeline_and_skips_third_model_call`
- `test_storage.StorageTests.test_history_and_daily`
- `test_update.Update.test_approved_revision_without_changes`
- `test_update.Update.test_legacy_literal_note`
- `test_update.Update.test_synthetic`

**M5** в `ai_journal/commit.py`. Запущено 95 тестов, код 1, 34,339 с.

```diff
-                     _replace(path, data, item["new"])
+                     continue
```

Упавшие методы (подтесты объединены по методу).

- `test_commit.CommitTests.test_prepared_keep_recovery_and_commit`
- `test_commit.CommitTests.test_process_lock`
- `test_commit.CommitTests.test_replace_matrix`
- `test_commit.CommitTests.test_rollback_retry`
- `test_update.Update.test_recovery`

**M6** в `ai_journal/demo_transport.py`. Запущено 95 тестов, код 1, 34,257 с.

```diff
-             if item_kind not in {"reasoning", "agent_message"}:
+             if item_kind not in {"reasoning", "agent_message", "command_execution", "mcp_tool_call"}:
```

Упавшие методы (подтесты объединены по методу).

- `test_demo.Guard.test_native_https_fallback_requires_a_separate_valid_answer`
- `test_demo.Guard.test_only_one_completed_answer_without_tool_events`
- `test_demo.Guard.test_reconnect_timeout_requires_valid_attempt_numbers_and_a_completed_answer`
- `test_demo.Guard.test_rejected_item_diagnostic_contains_only_recognized_event_types`

**M7** в `ai_journal/storage.py`. Запущено 95 тестов, код 1, 29,738 с.

```diff
-         changes[key] = op
+         if action == "revise" and key in view.topics:
+             view.topics[key].update(title="Mutated title", category="Mutated category", filename="Mutated title")
+         changes[key] = op
```

Упавшие методы (подтесты объединены по методу).

- `test_presentation.PresentationTests.test_organized_names_stick_and_pending_items_do_not_join_catalog`

**M8** в `ai_journal/source.py`. Запущено 95 тестов, код 1, 35,282 с.

```diff
-     except RecursionError as exc:
-         raise ValueError("JSON nesting exceeds the parser limit") from exc
+     except RecursionError:
+         raise
```

Упавшие методы (подтесты объединены по методу).

- `test_source.SourceTests.test_excessively_nested_json_is_an_input_error`

**M9** в `ai_journal/demo_transport.py`. Запущено 95 тестов, код 1, 37,545 с.

```diff
-     if timeout:
+     if False and timeout:
```

Упавшие методы (подтесты объединены по методу).

- `test_demo.Guard.test_reconnect_timeout_requires_valid_attempt_numbers_and_a_completed_answer`

**M10** в `ai_journal/demo_transport.py`. Запущено 95 тестов, код 1, 37,541 с.

```diff
-     if message in (notice, prefix + "request timed out"):
+     if message == notice:
```

Упавшие методы (подтесты объединены по методу).

- `test_demo.Guard.test_native_https_fallback_requires_a_separate_valid_answer`

## Продолжение red/green после согласования

Проверены 26 дополнительных мутаций. Использована команда `python -B -m unittest -v <полные имена оставшихся тестов модуля>` с `PYTHONPATH`, указывающим на `tests` соответствующей временной копии. Метод, уже давший red, исключался из следующей серии. Упавшие методы указаны в итоговой карте.

| Мутация | Модуль | Изменение | Тестов | Код | Упавшие методы |
|---|---|---|---:|---:|---:|
| N01 | agent.py | Упрощена проверка схемы | 12 | 1 | 4 |
| N02 | agent.py | Нарушены проекция и отбор категорий | 12 | 1 | 3 |
| N03 | agent.py | Изменены ошибки, маскирование и таймаут | 12 | 1 | 4 |
| N04 | demo_transport.py | Нарушены фильтры окружения, профиля, каталога, повторов и диагностики | 6 | 1 | 5 |
| N05 | demo.py | Скрыта причина отказа команды demo | 6 | 1 | 1 |
| N06 | publication.py | Восстановление публикации всегда считает публикацию незавершённой | 6 | 1 | 1 |
| N07 | publication.py | Пропущены проверки внешних правок и пересборки | 6 | 1 | 2 |
| N08 | presentation.py | Пропущены проверки канонической транзакции и ревизии, отключена пересборка | 6 | 1 | 3 |
| N09 | source.py | Смещены локаторы, слиты ID источников, fingerprint зависит только от ключа | 8 | 1 | 2 |
| N10 | source.py | Ослаблены правила входа и заменена публикация снимка | 8 | 1 | 3 |
| N11 | state.py | Ослаблены проверки checkpoint, входа, блокировки и ошибок записи | 6 | 1 | 4 |
| N12 | commit.py | Пропущены проверки состава входов и копий, изменена очистка | 6 | 1 | 4 |
| N13 | storage.py | Ослаблены проверки версий, повторов, споров и staging | 8 | 1 | 7 |
| N14 | validate.py | Ослаблены проверки пакета, авторства и дублей | 14 | 1 | 6 |
| N15 | validate.py | Ослаблены ограничения области, повторов и разрешения споров | 14 | 1 | 9 |
| N16 | __main__.py | Убрана проверка пути state.json | 1 | 0 | 0 |
| N17 | agent.py | Снимки с неправильными признаками допуска передаются в адаптер | 1 | 1 | 1 |
| N18 | commit.py | Пропущена сверка хеша подготовленного файла или резервной копии | 2 | 1 | 2 |
| N19 | publication.py | Пропущен возврат прежних страниц публикации | 1 | 1 | 1 |
| N20 | source.py | Слиты ID источников, повторная публикация ошибочно отклонена | 3 | 1 | 2 |
| N21 | state.py | Принят пустой run ID и изменён путь файла блокировки | 2 | 1 | 2 |
| N22 | storage.py | Скрыта ошибка записи staging | 1 | 1 | 1 |
| N23 | source.py | Убрана проверка признака символической ссылки | 1 | 1 | 1 |
| N24 | validate.py | Удалено копирование пакета и отброшены результаты unchanged | 3 | 1 | 2 |
| N25 | validate.py | Пропущена проверка fingerprint снимка | 3 | 1 | 1 |
| N26 | source.py | Числовой project преобразован в строку | 1 | 1 | 1 |

N16 прошла без падений. Проверка обработки признака ссылки упала на N23. Проверка недопустимой конфигурации осталась зелёной на N20 и упала на N26. Первая сводка остановилась при разборе Windows-переносов после зелёного прогона. Данные восстановлены из сохранённых журналов.

После восстановления SHA-256 всех 75 отслеживаемых файлов совпали в каждой из 29 проверенных копий. Полный офлайн-набор `python -B -m unittest discover -s tests -v` дал код 0 в трёх чистых копиях и в исходном репозитории. В каждом прогоне 94 прошли, один пропущен. Длительность в копиях — 24,435 / 23,706 / 20,441 с, в исходном репозитории — 24,254 с.

Журналы сохранены во временных каталогах `AIJournal-mutation-c2j2byhg`, `AIJournal-mutation-254dlm2e` и `AIJournal-mutation-26tyi2cq`. Карточка и план обновлены по согласованным замечаниям. Критерии P1 сохранены.

### Карта red/green

Первая серия дала red для 26 методов, дополнительные серии — ещё для 67. Исторический red одного теста T-02 подтверждён рабочим отчётом, текущий green повторно проверен.

**Red/green подтверждён для 94/95 методов, включая все 94 исполняемых на этой Windows.** Реальная файловая символическая ссылка пропущена из-за WinError 1314. Требование по всем 95 остаётся открытым. Падение отдельного теста с подменённым признаком ссылки не заменяет пропущенную проверку.

| Метод | Доказательство red | Восстановленный код |
|---|---|---|
| `test_agent.SchemaTests.test_actions` | N01 | Прошёл |
| `test_agent.SchemaTests.test_exact_fields` | N01 | Прошёл |
| `test_agent.SchemaTests.test_types_and_domains` | N01 | Прошёл |
| `test_agent.TransportTests.test_bad_selection` | N17 | Прошёл |
| `test_agent.TransportTests.test_errors_redacted` | N03 | Прошёл |
| `test_agent.TransportTests.test_nested_values_rejected` | N02 | Прошёл |
| `test_agent.TransportTests.test_no_consent` | N03 | Прошёл |
| `test_agent.TransportTests.test_no_isolation` | N03 | Прошёл |
| `test_agent.TransportTests.test_no_stale_or_partial_success` | N01 | Прошёл |
| `test_agent.TransportTests.test_organization_catalog_is_sent_in_the_same_prompt` | N02 | Прошёл |
| `test_agent.TransportTests.test_projection` | N02 | Прошёл |
| `test_agent.TransportTests.test_success_and_boundary` | N03 | Прошёл |
| `test_commit.CommitTests.test_cleanup_retry` | N12 | Прошёл |
| `test_commit.CommitTests.test_inputs` | N12 | Прошёл |
| `test_commit.CommitTests.test_invalid_artifacts` | N18 | Прошёл |
| `test_commit.CommitTests.test_prepared_keep_recovery_and_commit` | M5 | Прошёл |
| `test_commit.CommitTests.test_process_lock` | M5 | Прошёл |
| `test_commit.CommitTests.test_recovery_refuses_damage_before_rollback` | N18 | Прошёл |
| `test_commit.CommitTests.test_replace_matrix` | M5 | Прошёл |
| `test_commit.CommitTests.test_rollback_retry` | M5 | Прошёл |
| `test_commit.CommitTests.test_tampered_second_artifact_cleans_private_copies` | N12 | Прошёл |
| `test_commit.CommitTests.test_unchanged_and_expired` | N12 | Прошёл |
| `test_demo.Guard.test_cli_rejects_external_paths_and_reports_missing_auth` | N05 | Прошёл |
| `test_demo.Guard.test_demo_home_is_separate_and_rejects_profile_overlap` | N04 | Прошёл |
| `test_demo.Guard.test_native_auth_scope_and_environment` | N04 | Прошёл |
| `test_demo.Guard.test_native_https_fallback_requires_a_separate_valid_answer` | M6, M10 | Прошёл |
| `test_demo.Guard.test_only_one_completed_answer_without_tool_events` | M6 | Прошёл |
| `test_demo.Guard.test_real_adapter_cannot_start_a_third_process` | N04 | Прошёл |
| `test_demo.Guard.test_reconnect_timeout_requires_valid_attempt_numbers_and_a_completed_answer` | M6, M9 | Прошёл |
| `test_demo.Guard.test_rejected_item_diagnostic_contains_only_recognized_event_types` | M6 | Прошёл |
| `test_demo.Guard.test_text_only_catalog_removes_model_tool_metadata` | N04 | Прошёл |
| `test_demo.Guard.test_unknown_top_level_error_rejects_a_valid_turn_and_masks_details` | N04 | Прошёл |
| `test_demo.Scenario.test_demo_reuses_real_python_pipeline_and_skips_third_model_call` | M2, M4 | Прошёл |
| `test_presentation.PresentationTests.test_canonical_pending_and_edited_generated_page_are_preserved` | N08 | Прошёл |
| `test_presentation.PresentationTests.test_failure_after_commit_keeps_new_pages` | N06 | Прошёл |
| `test_presentation.PresentationTests.test_failure_before_commit_rolls_back_without_touching_user_files` | N19 | Прошёл |
| `test_presentation.PresentationTests.test_full_rebuild_restores_a_lost_set_in_the_same_vault` | N07, N08 | Прошёл |
| `test_presentation.PresentationTests.test_layout_links_stable_names_and_idempotence` | N08 | Прошёл |
| `test_presentation.PresentationTests.test_organized_names_stick_and_pending_items_do_not_join_catalog` | M7 | Прошёл |
| `test_presentation.PresentationTests.test_recovery_stops_when_a_touched_page_was_edited` | N07 | Прошёл |
| `test_source.SourceTests.test_allowlist_and_locators` | N09 | Прошёл |
| `test_source.SourceTests.test_concurrent_retries` | N20 | Прошёл |
| `test_source.SourceTests.test_config` | N26 | Прошёл |
| `test_source.SourceTests.test_conflict` | N10 | Прошёл |
| `test_source.SourceTests.test_empty_and_distinct_sources` | N20 | Прошёл |
| `test_source.SourceTests.test_excessively_nested_json_is_an_input_error` | M8 | Прошёл |
| `test_source.SourceTests.test_link` | — | Пропущен |
| `test_source.SourceTests.test_mixed_batch` | N10 | Прошёл |
| `test_source.SourceTests.test_paths` | M1b | Прошёл |
| `test_source.SourceTests.test_recovery` | N10 | Прошёл |
| `test_source.SourceTests.test_repeat_and_edit` | N09 | Прошёл |
| `test_state.StateTests.test_failed_processing_publish_and_retry` | N11 | Прошёл |
| `test_state.StateTests.test_invalid_inputs` | N11 | Прошёл |
| `test_state.StateTests.test_invalid_run` | N21 | Прошёл |
| `test_state.StateTests.test_invalid_state` | N11 | Прошёл |
| `test_state.StateTests.test_process_death` | N21 | Прошёл |
| `test_state.StateTests.test_process_lock` | N11 | Прошёл |
| `test_state.StateTests.test_relative_runtime_stays_locked_to_original_directory` | T-02, рабочий отчёт | Прошёл |
| `test_state.StateTests.test_selection_and_explicit_commit` | M2 | Прошёл |
| `test_storage.StorageTests.test_conflict_and_decision` | N13 | Прошёл |
| `test_storage.StorageTests.test_guard` | N13 | Прошёл |
| `test_storage.StorageTests.test_historical_replay` | N13 | Прошёл |
| `test_storage.StorageTests.test_history_and_daily` | M4 | Прошёл |
| `test_storage.StorageTests.test_invalid_versions` | N13 | Прошёл |
| `test_storage.StorageTests.test_no_events` | N13 | Прошёл |
| `test_storage.StorageTests.test_pending_keep_cannot_authorize_revision` | N13 | Прошёл |
| `test_storage.StorageTests.test_prior_dispute_in_next_daily` | N13 | Прошёл |
| `test_storage.StorageTests.test_retry` | N22 | Прошёл |
| `test_update.Update.test_approved_revision_without_changes` | M2, M4 | Прошёл |
| `test_update.Update.test_boundaries` | M1b | Прошёл |
| `test_update.Update.test_decision` | M2 | Прошёл |
| `test_update.Update.test_errors` | M2 | Прошёл |
| `test_update.Update.test_keep_without_changes` | M2 | Прошёл |
| `test_update.Update.test_legacy_literal_note` | M2, M4 | Прошёл |
| `test_update.Update.test_model_cannot_borrow_decision_snapshot` | M2 | Прошёл |
| `test_update.Update.test_projects_and_config_binding` | M2 | Прошёл |
| `test_update.Update.test_recovery` | M2, M5 | Прошёл |
| `test_update.Update.test_symlink_rejected_before_read` | N23 | Прошёл |
| `test_update.Update.test_synthetic` | M2, M4 | Прошёл |
| `test_validate.ValidationTests.test_ambiguous_current` | N14, N15 | Прошёл |
| `test_validate.ValidationTests.test_atomic_and_duplicate` | N14, N15 | Прошёл |
| `test_validate.ValidationTests.test_authorship` | N14 | Прошёл |
| `test_validate.ValidationTests.test_create_identity_and_collision` | N14, N15 | Прошёл |
| `test_validate.ValidationTests.test_fake_paraphrase_contract_only_not_model_quality` | N24 | Прошёл |
| `test_validate.ValidationTests.test_keep_fresh_only` | N15 | Прошёл |
| `test_validate.ValidationTests.test_minimal_current` | N15 | Прошёл |
| `test_validate.ValidationTests.test_no_bypass_or_replay` | M3 | Прошёл |
| `test_validate.ValidationTests.test_project` | N15 | Прошёл |
| `test_validate.ValidationTests.test_reference` | M3 | Прошёл |
| `test_validate.ValidationTests.test_revise_fresh_only` | N15 | Прошёл |
| `test_validate.ValidationTests.test_revise_independent` | N24 | Прошёл |
| `test_validate.ValidationTests.test_same_text_known_change` | N14, N15 | Прошёл |
| `test_validate.ValidationTests.test_same_text_requires_known_change` | N15 | Прошёл |
| `test_validate.ValidationTests.test_snapshot` | N25 | Прошёл |
| `test_validate.ValidationTests.test_wire` | N14 | Прошёл |

Сырые логи и `results.json` сохранены во временных каталогах `AIJournal-mutation-7hlt6yz9`, `AIJournal-mutation-2nalq80q` и `AIJournal-mutation-pn6qqxjt`.

При первоначальном ревью правки карточки и плана ожидали согласования. После подтверждения автора обновлены оба документа. Исходники, архитектура, Skill и тесты в рабочем дереве совпадают с HEAD.
