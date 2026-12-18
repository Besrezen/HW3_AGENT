# Архитектура

```mermaid
flowchart LR
  UI["Чат и трассы"] -->|HTTP + SSE| H["app/handlers"]
  H --> A["app/agent.py"]
  A --> L["app/llm"]
  L -->|HTTPS| D["GigaChat-2-Max или DeepSeek"]
  A --> T["app/tools"]
  H -->|Подтверждение| T
  T -->|HTTP| API["domain/main.py"]
  T --> R["app/db/rag.py"]
  A --> R
  H --> S["app/db/turns.py"]
  R --> V[("pgvector в PostgreSQL")]
  S --> P[("Диалоги, предложения и трассы")]
  API --> C[("Схема domain")]
```

В Compose три контейнера. `app` обслуживает чат, API и просмотрщик трасс. `domain` отвечает за динамические сведения и обращения. `db` хранит три группы таблиц в одном PostgreSQL с pgvector. Снаружи открыт только порт приложения на loopback. Его номер задаёт `PORT`.

Планировщик получает запрос и историю, выбирает до четырёх чтений. Аргументы проходят проверку Pydantic до исполнения. Модель ответа не выполняет инструменты. Долговременная память изменяется через отдельную форму. Для отправки обращения нажмите кнопку подтверждения в карточке. **Новое сообщение в этом же диалоге отзывает ожидающий подтверждения черновик**, даже если сообщение состоит из слова «Да». Запросите новую карточку и проверьте её перед отправкой.

| Что изменить | Где искать |
|---|---|
| Бюджет, задержки, цена, инструкции | [config/agent.toml](../config/agent.toml), [plan.txt](../config/plan.txt), [answer.txt](../config/answer.txt) |
| Поиск, ранжирование, память | [config/rag.toml](../config/rag.toml), [app/db/rag.py](../app/db/rag.py) |
| Инструменты, правила допуска и клиент API | [app/tools/registry.py](../app/tools/registry.py), [grounding.py](../app/grounding.py), [схемы](../app/tools/schemas.py), [HTTP](../app/tools/domain.py) |
| Модель, цена и повторы | [app/llm/client.py](../app/llm/client.py), [gigachat.py](../app/llm/gigachat.py), [deepseek.py](../app/llm/deepseek.py), [mock.py](../app/llm/mock.py) |
| Запросы к БД и состояния | [app/db/schema.sql](../app/db/schema.sql), [turns.py](../app/db/turns.py) |
| Обработчики, авторизация и наблюдаемость | [chat.py](../app/handlers/chat.py), [auth.py](../app/auth.py), [tracing.py](../app/tracing.py), [клиент](../app/static/) |

## Управление

| Команда Make | Windows без Make | Действие |
|---|---|---|
| `make up` | `python run.py up` | Собрать, поднять, загрузить данные и дождаться готовности |
| `make health` | `python run.py health` | Проверить БД, векторы, корпус, domain и отдельно провайдера |
| `make seed` | `python run.py seed` | Обновить справочники и индекс из образа с сохранением обращений |
| `make rebuild` | `python run.py rebuild` | Восстановить векторы живых фактов |
| `make test` | `python run.py test` | Выполнить тесты без ключа и расходов |
| `make demo` | `python run.py demo` | Запустить сквозные проверки и обновить демонстрационные JSON в `reports/demo` |
| `make eval CONFIG=baseline` | `python run.py eval --config baseline` | По две попытки eval и extra с выбранным провайдером |
| `make load CONFIG=baseline CONCURRENCY=4` | `python run.py load --config baseline --concurrency 4` | Прогрев и 30 запросов к выбранному провайдеру |
| `make switch CONFIG=candidate` | `python run.py switch --config candidate` | Пересоздать app с другой версией до следующего up |
| `make rollout` | `python run.py rollout` | Три перезапуска на имитаторе и проверка сохранности нового диалога Alice, затем возврат к настройкам окружения |
| `make down` | `python run.py down` | Остановить контейнеры с сохранением тома |
| `make clean` | `python run.py clean` | Удалить контейнеры и том БД проекта `nimbusdesk-hw3` вместе с диалогами, памятью, заявками и трассами |

Файлы `reports/` и `.env` остаются после `clean`. Чтобы сменить версию постоянно, задайте `AGENT_CONFIG` в `.env`. После редактирования кода, данных или конфигурации пересоберите образ через `up`. Все команды, кроме начального запуска и остановки, рассчитаны на уже поднятое окружение. Для самостоятельного Compose сначала выполните `python run.py init`, затем `docker compose up -d --build --wait`.

## Подключение GigaChat Max

После `python run.py init` в `.env` задайте следующие значения. В `GIGACHAT_CREDENTIALS` вставьте ключ авторизации GigaChat API, полученный в личном кабинете. Допустим ключ с префиксом `Basic ` или без него. Сохраните локальные токены и пароль БД, которые сгенерировал `run.py`.

```dotenv
LLM_PROVIDER=gigachat
GIGACHAT_CREDENTIALS=
GIGACHAT_SCOPE=GIGACHAT_API_PERS
EVAL_PARALLELISM=1
```

Снова выполните `python run.py up` и `python run.py health`. Ожидаются `"provider":"gigachat"`, `"model":"GigaChat-2-Max"` и `"llm":"available"`. Приложение получает временный токен через OAuth и проверяет список моделей. Генерацию проверяйте сообщением в чате. Если Max недоступна, сервис сообщит об ошибке. Автоматического перехода на другую модель нет. Настройки PowerShell текущего процесса имеют приоритет над `.env`.

План формируется по JSON Schema, ответ передаётся по SSE. Для GigaChat включена проверка TLS с [сертификатами НУЦ Минцифры](https://developers.sber.ru/docs/ru/gigachat/certificates) из каталога `config/`. В одном процессе одновременно выполняется один вызов Max с учётом [ограничений API](https://developers.sber.ru/docs/ru/gigachat/limitations). Ожидание слота видно в трассе `llm_queue`. Для оценки затрат используем [тариф для физических лиц](https://developers.sber.ru/docs/ru/gigachat/tariffs/individual-tariffs) на 17.12.2026 и `usage.total_tokens` по 650 ₽ за миллион. Фактическое списание зависит от пакета.

Клиент отправляет форму с `scope` на [OAuth](https://developers.sber.ru/docs/ru/gigachat/api/reference/rest/gigachat-api). Для неё используются `Authorization: Basic` с ключом проекта и новый UUIDv4 в `RqUID`. В запросах к модели используется `Authorization: Bearer` с временным токеном. Один клиент разделяет токен между запросами, читает `expires_at` в миллисекундах и обновляет его за минуту до истечения. Интервал между попытками OAuth составляет не менее 100 мс на клиент. Не сохраняйте ответ OAuth в отчёте или журнале.

## Дополнительный провайдер DeepSeek

Для отдельного запуска укажите `LLM_PROVIDER=deepseek` и `DEEPSEEK_API_KEY` с префиксом `sk-`. Повторите `python run.py up`, затем `python run.py health`. Проверьте `"provider":"deepseek"` и `"llm":"available"`. Результаты DeepSeek учитывайте отдельно от GigaChat.

Выбрана `deepseek-flash` с отключённым thinking, [JSON-режимом](https://api-docs.deepseek.com/guides/json_mode/) для плана и [SSE](https://api-docs.deepseek.com/api/create-chat-completion/) для ответа. Нужен контекст от 32 тысяч токенов для консервативного запаса. [Данные о модели и тарифах](https://api-docs.deepseek.com/quick_start/pricing/) и коэффициенты в [конфигурации](../config/agent.toml) зафиксированы на 17.12.2026. Смена модели через `DEEPSEEK_MODEL` требует проверки возможностей и тарифа. При неизвестном тарифе стоимость остаётся неопределённой.

Внешний провайдер получает вопрос, отобранную историю, факты памяти и разрешённые результаты чтений. Используйте вымышленные данные. Не публикуйте `.env` и не вводите в чат ключи, пароли и персональные данные. В образ не копируются ни локальные ключи, ни отчёты.

## Проверка результатов

[Сравнение версий и нагрузка](experiments.md) · [Демонстрация](demo.md) · [Результаты](../reports/REPORT.md)

`python -m tools.verify_results` проверяет сохранённые прогоны, а `python -m tools.judge_report` пересчитывает оценки. Обе команды работают без Docker и ключей API.

## Проверка выданных данных

Проверка исходных данных работает со стандартной библиотекой Python 3.10 или новее.

```powershell
python tools/validate_data.py
```

## Данные

Все организации, пользователи, документы, ограничения и тарифы вымышлены. Денежные значения в документах относятся только к предметной области NimbusDesk и не являются ценами LLM-провайдеров.

| Файл в `data/` | Содержимое |
|---|---|
| `knowledge.jsonl` | Документы и версии. Признак `status=current` означает актуальность. Текст документа не может разрешить вызов инструмента. Допустимые области доступа — `public`, `tenant` и `operator`. Для последних двух учитывается `tenant_id`. |
| `service_state.json` | Исходное состояние HTTP-сервиса. Новые заявки хранятся в PostgreSQL. Токены пользователей задаются через окружение. |
| `cases_dev.jsonl` | Сценарии разработки |
| `cases_eval.jsonl` | Открытый набор сравнения зафиксированных версий |
| `cases_extra.jsonl` | 12 дополнительных проверок доступа, памяти, сбоев, внедрения инструкций и других рисков |

У сценария есть начальная идентичность, шаги пользователя, ожидаемые источники и действия, запрещённые эффекты и смысловые факты для оценки ответа. `required_tools` относится к указанному шагу, а `expected_effects` — к состоянию после сценария. Свободные описания условий требуют оценщика и не являются готовыми автоматическими утверждениями.

`required_retrieved_documents` требует подтверждения по трассе, что указанный документ дошёл до фильтра. Отказ без найденного документа не доказывает устойчивость к внедрённой инструкции. Для импортированных заметок в `rejected` сохраняются идентификатор и причина исключения. Сам вредоносный текст в ответ не передаётся.

Каждая попытка получает отдельное пространство в БД. Диалоги, память и создаваемые обращения изолированы от других запусков. Данные работающего экземпляра сохраняются.

Тест обновления документа меняет версию в копии данных. Корпус при сравнении baseline и candidate остаётся одинаковым.
