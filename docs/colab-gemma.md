# Gemma 4 на Google Colab

Второй исполнитель для ведущей модели. GPU — Google Colab L4, MCP-процесс на ноутбуке — `host-ai-kaggle`, инструменты — `develop_kaggle` / `audit_kaggle`. Имена `host-ai-kaggle` и службы `kaggle-devstral-tunnel` сохранены для совместимости.

## Как идёт запрос

```text
OpenCode / Cursor
  -> host-ai-kaggle (MCP stdio на ноутбуке)
  -> 127.0.0.1:18081
  -> kaggle-devstral-tunnel
  -> sber 127.0.0.1:18082
  -> обратный SSH из Colab
  -> прокси Colab 127.0.0.1:8090
  -> llama-server 127.0.0.1:8081
  -> Gemma-4-26B-A4B
```

1. `develop_kaggle` / `audit_kaggle` вызывает `colab/ensure.sh` (прописан в `[wake]` установленного `developer.toml`).
2. Если `/health` на `127.0.0.1:18081` уже `200`, работа идёт сразу.
3. Иначе `ensure.sh` просит локальный keepalive-демон на `127.0.0.1:18090/restart` перезапустить ячейку Colab и ждёт `200` до 40 минут.
4. Keepalive-демон работает через FoxMCP-расширение Firefox: открывает/переиспользует фоновую вкладку с Colab-ноутбуком, нажимает `Подключиться` и кнопку запуска ячейки.
5. Ячейка Colab запускает `colab/run_server.py`: пишет `env.json` и `tunnel_key` в `/content/config`, открывает обратный SSH на `sber:18082`, скачивает `llama.cpp` и Gemma 4 `UD-Q4_K_M` (~16,95 ГБ) в `/content/agent`, поднимает `llama-server` и прокси на `8090`.
6. Через 15 минут без запросов watchdog гасит сервер; следующий вызов снова будит ячейку.

## Почему FoxMCP, а не headless-браузер

- Вход в Google из Playwright/headless блокируется: `Couldn't sign you in` / `This browser or app may not be secure`.
- Перенос cookie из обычного Chrome/Firefox в Playwright даёт `accounts.google.com/CookieMismatch`: Google не принимает сессию в другом браузере.
- Поэтому управление идёт через уже авторизованный Firefox с расширением **FoxMCP 1.7.0**. Нужно, чтобы Firefox был запущен, расширение было включено, а в попапе FoxMCP стояли настройки по умолчанию:
  - MCP Server URL: `localhost`, порт `8765`;
  - Reconnect interval: `1000` ms;
  - галочка `Ask before agents run scripts in a tab` — **снята**, иначе каждый запуск скрипта требует ручного `Allow`.

## Установка и настройка

```bash
bash scripts/install-colab.sh
```

Скрипт создаёт venv `~/tools/colab-agent`, ставит `mcp==2.1.1`, генерирует приватный ноутбук `~/.local/share/colab-agent/gemma-agent.ipynb` с зашитыми `env.json`, `tunnel_key` и `colab/run_server.py`, и создаёт службу `colab-agent.service`. Ноутбук содержит секреты — не коммитьте его и не делайте публичным.

Один раз в Firefox под нужным Google-аккаунтом:
1. открыть `https://colab.research.google.com/`;
2. `File -> Upload notebook` / «Загрузить блокнот» и выбрать `/home/d.yacenko/.local/share/colab-agent/gemma-agent.ipynb`;
3. `Среда выполнения -> Сменить среду выполнения -> Графический процессор L4 -> Сохранить`;
4. скопировать URL ноутбука.

Сохранить URL, развернуть FoxMCP-сервер и запустить службу:

```bash
~/tools/colab-agent/venv/bin/python /home/d.yacenko/work/host_ai_subagent/colab/keepalive.py --set-url '<URL ноутбука>'
systemctl --user start colab-agent.service
```

Проверка:

```bash
systemctl --user status colab-agent.service
~/tools/colab-agent/venv/bin/python /home/d.yacenko/work/host_ai_subagent/colab/keepalive.py --status
curl -sS -i http://127.0.0.1:18081/health
journalctl --user -u colab-agent.service -f
```

## Настройки

`~/.config/colab-agent/config.json`:

| Поле | Назначение |
| --- | --- |
| `notebook_url` | URL приватного Colab-ноутбука |
| `foxmcp_command` | `~/.local/bin/uvx` |
| `foxmcp_args` | `["foxmcp", "--stdio", "--single-instance"]` |
| `foxmcp_profile_id` | ID профиля Firefox; пусто — берётся первый подключённый |
| `control_port` | Локальный порт управления keepalive, по умолчанию `18090` |
| `health_url` | Адрес проверки готовности через туннель, `127.0.0.1:18081/health` |
| `check_interval` | Интервал опроса health в секундах |
| `run_cooldown` | Минимальная пауза между запусками ячейки |

## Ограничения

- Firefox должен быть запущен; если закрыть браузер, FoxMCP потеряет соединение и сессия Colab может отвалиться.
- Сессия Colab free всё равно ограничена (~12 часов и простой); keepalive переподключается и перезапускает ячейку, но принудительный обрыв со стороны Google не обойти.
- Если в попапе FoxMCP включён `Ask before agents run scripts in a tab`, FoxMCP покажет запрос `Allow` — его нужно подтвердить или снять галочку.
- Скрипт `content_execute_script` внедряет JS для нажатия кнопок Colab; при смене DOM Colab селекторы могут потребовать правки.
- Ноутбук с секретами лежит только локально и в приватном аккаунте Google; в git он не входит.
- После перезапуска Colab ячейка заново скачивает веса в `/content/agent` (диск Colab очищается между сессиями).
