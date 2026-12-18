# Host AI Subagent

Локальный исполнитель для Codex CLI и других MCP-клиентов. Codex формулирует задачу и проверяет результат. Локальная модель на `llama-server` выбирает нужные файлы и исследует их через Harness. Профили `coding`, `data` и `ml` задают фокус анализа. Стартовая версия читает исходники и конфигурации, возвращает выводы с путями и строками, хешами источников и метриками прогона.

## Быстрый старт

Понадобятся Linux, Python 3.12+ и доступный на loopback совместимый `llama-server`. Пример настроен на Qwen4‑35B‑A3B, контекст 65 536 и `reasoning_effort = "high"`. Алиас и окно должны совпасть с `GET /props`. Для установки модели и выбора совместимой сборки см. [инструкцию запуска](docs/codex-cli.md).

```bash
git clone https://github.com/d-yacenko/host_ai_subagent.git
cd host_ai_subagent
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest -q
```

Перенесите таблицу из [примера Codex](examples/codex.config.toml) в `~/.codex/config.toml`, подставьте абсолютные пути к установленной команде и [конфигурации](examples/subagent.toml). Для первого запуска оставьте синтетическую папку из примера. Запустите новый сеанс Codex и попросите его вызвать `subagent_status`, затем `analyze_workspace` с задачей «Найди ошибку в subtotal, проверь ожидаемое поведение и укажи строки». Настройка для отдельного сервера использует MCP поверх SSH. [Инструкция для Codex CLI и SSH](docs/codex-cli.md).

| MCP-инструмент | Контракт |
| --- | --- |
| `subagent_status()` | Проверяет доступность runtime, алиас модели и размер контекста |
| `analyze_workspace(task, profile="coding")` | Возвращает `run_id`, состояние, сводку, подтверждающие чтения и метрики |

При смене проекта настройте `workspace` у процесса MCP и откройте новый сеанс. Используйте отдельную рабочую копию с материалами, которые разрешено анализировать и пересказывать в Codex. Задача и возвращаемая сводка становятся частью контекста ведущего.

## Передача разработки

- [Архитектура и ограничения текущей версии](docs/architecture.md)
- [Установка и подключение к Codex CLI](docs/codex-cli.md)
- [Порядок реализации, контракты и приёмка](docs/implementation-plan.md)
- [Уроки прототипа и методика измерения качества](docs/lessons-and-evaluation.md)
- [Раунд 1 субагента-разработчика](docs/developer-round-1.md)
- [Автоматическое делегирование из Cursor](docs/auto-delegation.md)
- [Gemma 4 на Google Colab](docs/colab-gemma.md)
- [Gemma 4 на Kaggle (предыдущий вариант)](docs/kaggle-devstral.md)
- [Что сейчас запущено](docs/runtime.md)

Первый этап реализации после передачи — прогон на целевом runtime и небольшой контрольной выборке. Очередь фоновых задач, правки в отдельном worktree, запуск проверок и инструменты для данных и ML описаны в плане.

В Cursor и OpenCode работают два исполнителя. `host-ai-developer` вызывает Qwen на `host` через службу `laa-md-tunnel` и инструменты `develop` / `audit`. `host-ai-kaggle` вызывает Gemma 4 26B A4B на Google Colab через службу `kaggle-devstral-tunnel` и инструменты `develop_kaggle` / `audit_kaggle`; выключенную сессию вызов поднимает сам. Оба процесса стартуют на ноутбуке и видят открытый проект. Схема туннелей и служб — в [runtime](docs/runtime.md), подключение Kaggle — в [отдельной инструкции](docs/kaggle-devstral.md).
