# Установка и подключение Codex CLI

## 1. Подготовить локальную модель

Пригодится существующий Linux-сервер с доступным GPU и отдельной папкой для весов. Для общей машины первым вариантом возьмите уже работающий `llama-server`. На чистой машине установите совместимую сборку по upstream-инструкции и загрузите GGUF для Qwen4‑35B‑A3B. При разделении файла сохраните все части в одной папке и проверьте контрольные суммы. Аппаратный профиль, номер сборки runtime, источник и контрольные суммы весов стоит записать вместе с результатами. [Руководство llama.cpp](https://github.com/ggml-org/llama.cpp) · [Модель Qwen4‑35B‑A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B).

Пример минимальных аргументов. Пути и окно выбирает оператор, а GPU-offload подбирается для конкретной памяти.

```bash
llama-server -m /srv/models/model.gguf --alias Qwen4-35B-A3B \
  --host 127.0.0.1 --port 18080 -c 65536 -np 1 --jinja
```

Harness ожидает `GET /props` с `model_alias` и `default_generation_settings.n_ctx`, точный `POST /v1/chat/completions/input_tokens` и обычный `POST /v1/chat/completions` с поддержкой JSON tool calls. Проверяйте эти возможности на выбранной сборке. Пример TOML задаёт параметры thinking, семплирования и кеша. Поддержка отдельных параметров зависит от сборки и чат-шаблона. Для `xhigh` нужен сравнительный прогон при зафиксированных остальных настройках. [Управление thinking в Qwen4](https://huggingface.co/Qwen/Qwen4-35B-A3B#thinking-control).

```bash
curl -fsS http://127.0.0.1:18080/health
curl -fsS http://127.0.0.1:18080/props |
  jq '{model_alias, n_ctx: .default_generation_settings.n_ctx}'
curl -fsS http://127.0.0.1:18080/v1/chat/completions/input_tokens \
  -H 'Content-Type: application/json' \
  -d '{"model":"Qwen4-35B-A3B","messages":[{"role":"user","content":"Test"}]}'
```

Для первого контрольного прогона выделите один слот. Многослотовый runtime может сообщать другое доступное окно на слот. Остановка MCP-сеанса освобождает его процесс. Жизненным циклом модели управляет служба модели. Если модель общая, согласуйте GPU-слот и обслуживание с другими приложениями.

## 2. Установить MCP и выбрать транспорт

Установите Python-пакет по README рядом с workspace. Относительный `workspace` разрешается от файла TOML. Для Codex на той же машине используйте [готовый пример](../examples/codex.config.toml). Для Codex на другой машине установите этот же пакет на сервере и добавьте в конфиг клиента следующий блок с фактическим SSH-алиасом и путями без пробелов. SSH-ключ и доверенный ключ сервера настройте заранее. Обычная учётная запись запускает только процесс MCP с разрешённым рабочим деревом. Стандартный вывод удалённой команды занят протоколом.

```toml
[mcp_servers.host_ai_subagent]
command = "ssh"
args = ["-T", "-o", "BatchMode=yes", "subagent-host", "/opt/host-ai-subagent/.venv/bin/host-ai-subagent", "--config", "/opt/host-ai-subagent/examples/subagent.toml"]
enabled_tools = ["subagent_status", "analyze_workspace"]
startup_timeout_sec = 10
tool_timeout_sec = 180
default_tools_approval_mode = "prompt"
```

Проверьте `codex mcp list` и откройте новый диалог. Попросите выполнить `subagent_status`. При `ready=true` вызовите `analyze_workspace` на учебном примере. Таймаут Codex должен дать Harness время завершить свой внутренний дедлайн. [Настройка MCP в Codex CLI](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

## 3. Запустить ведущего

Если модель доступна в вашем аккаунте, установите в пользовательском конфиге Codex:

```toml
model = "gpt-6.2-sol"
model_reasoning_effort = "high"
```

Для основной задачи укажите ведущему целевой workspace, относительные пути, критерии приёмки и желаемые результаты. Например: «Через host_ai_subagent найди причину ошибочного subtotal, верни расположение и предложи минимальную правку. Сверь ответ с источниками». Учебный ответ должен обнаружить сложение в `pricing.py` при требуемом умножении из `requirements.md`. [Параметры модели в Codex](https://learn.chatgpt.com/docs/config-file/config-reference).

MCP доступен ведущему как инструмент делегирования. Если понадобится отдельный нативный профиль субагента Codex, он тоже сможет вызывать этот MCP. Модель самого нативного профиля определяет конфигурация Codex, а Qwen запускается внутри MCP Harness. [Субагенты в Codex](https://learn.chatgpt.com/docs/agent-configuration/subagents).

## 4. Подключить субагента-разработчика

`host-ai-developer` — второй процесс MCP. Ведущая модель вызывает `develop` и читает короткий отчёт: итог, пути и имена инструментов. Содержимое файлов в отчёт не входит, его видит локальная Qwen. Для сравнения сохраните `metrics.input_tokens` и `report_chars`. Первое — работа, оставшаяся на локальной модели. Второе — размер ответа, который видит ведущая модель.

В Cursor процесс запускается на ноутбуке и видит открытый проект. До llama он доходит по `http://127.0.0.1:18080`: это местный конец службы `laa-md-tunnel`, которая ведёт на `host`. Процесс llama не запускает и не останавливает. Подключение второго исполнителя описано в [инструкции Kaggle](kaggle-devstral.md).

Для Codex CLI процесс можно по-прежнему запустить на `host` по SSH. Тогда `127.0.0.1:18080` — это уже порт самой машины `host`, и туннель на ноутбуке не нужен.

В [примере](../examples/developer.toml) включены filesystem, fetch, sequential thinking и DuckDB. Git, GitHub, Jupyter, Playwright, Docker и container-use записаны и выключены. Git включайте на отдельном доверенном клоне. GitHub берёт токен из окружения процесса, не из файла. Jupyter, браузер и сокет Docker включайте, когда соответствующая среда уже запущена. `{workspace}` подставляется абсолютным путём рабочего каталога. Для `npx` нужен Node 24, для `uvx` — uv.

```toml
[mcp_servers.host_ai_developer]
command = "ssh"
args = ["-T", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "host", "/home/d.yacenko/host_ai_subagent/.venv/bin/host-ai-developer", "--config", "/home/d.yacenko/host_ai_subagent/examples/developer.toml"]
enabled_tools = ["developer_status", "develop"]
startup_timeout_sec = 20
tool_timeout_sec = 600
```

Сначала вызовите `developer_status`. При `ready=true` передайте одну короткую задачу и сверьте `report_chars` с `metrics.input_tokens`. Пока слот llama занят другим процессом, генерация ждёт этот слот.
