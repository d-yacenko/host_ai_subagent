# Gemma 4 на Google Colab

Второй исполнитель для ведущей модели. GPU — Google Colab L4, MCP-процесс на ноутбуке — `host-ai-colab`, инструменты — `develop_colab` / `audit_colab`. Ноутбук и каталог установки — `~/tools/host-ai-colab`; служба туннеля сохраняет историческое имя `kaggle-devstral-tunnel`.

## Как идёт запрос

```text
OpenCode / Cursor
  -> host-ai-colab (MCP stdio на ноутбуке)
  -> 127.0.0.1:18081
  -> kaggle-devstral-tunnel
  -> sber 127.0.0.1:18082
  -> обратный SSH из Colab
  -> прокси Colab 127.0.0.1:8090
  -> llama-server 127.0.0.1:8081
  -> Gemma-4-26B-A4B
```

1. `develop_colab` / `audit_colab` вызывает `colab/ensure.sh` (прописан в `[wake]` установленного `~/tools/host-ai-colab/developer.toml`).
2. Если `/health` на `127.0.0.1:18081` уже `200`, работа идёт сразу.
3. Иначе `ensure.sh` просит локальный keepalive-демон на `127.0.0.1:18090/restart` перезапустить ячейку Colab и ждёт `200` до 40 минут.
4. Keepalive-демон работает через Browser MCP-расширение Chrome: открывает/переиспользует фоновую вкладку с Colab-ноутбуком, нажимает «Подключиться» и кнопку запуска ячейки.
5. Ячейка Colab запускает `colab/run_server.py`: пишет `env.json` и `tunnel_key` в `/content/config`, открывает обратный SSH на `sber:18082`, скачивает `llama.cpp` и Gemma 4 `UD-Q4_K_M` (~16,95 ГБ) в `/content/agent`, поднимает `llama-server` и прокси на `8090`.
6. Через 15 минут без запросов watchdog гасит сервер; следующий вызов снова будит ячейку.

## Почему Browser MCP, а не headless-браузер

- Вход в Google из Playwright/headless блокируется: `Couldn't sign you in` / `This browser or app may not be secure`.
- Перенос cookie из обычного Chrome/Firefox в Playwright даёт `accounts.google.com/CookieMismatch`: Google не принимает сессию в другом браузере.
- Поэтому управление идёт через уже авторизованный Chrome с расширением **Browser MCP 2.5.0** (профиль Default, аккаунт `d.yacenko@gmail.com`, Colab Pro с L4). Chrome должен оставаться запущенным; расширение уже спарено с локальным демоном.

## Установка и настройка

```bash
bash scripts/install-colab.sh
```

Скрипт создаёт venv `~/tools/colab-agent`, ставит `mcp==2.1.1`, копирует пакет Browser MCP в `~/tools/colab-agent/browsermcp`, генерирует приватный ноутбук `~/.local/share/colab-agent/gemma-agent.ipynb` с зашитыми `env.json`, `tunnel_key` и `colab/run_server.py`, и создаёт службу `colab-agent.service`. Ноутбук содержит секреты — не коммитьте его и не делайте публичным.

Ноутбук уже загружен в аккаунт `d.yacenko@gmail.com`:
`https://colab.research.google.com/drive/1IfjXDAfYDz73aQMap903p7EDf93OZOXV`
В нём выставлен рантайм **L4 GPU**.

Если ноутбук нужно загрузить заново: открыть Colab, «Загрузить блокнот» и выбрать `~/.local/share/colab-agent/gemma-agent.ipynb`, затем выбрать L4 и сохранить URL:

```bash
~/tools/colab-agent/venv/bin/python /home/d.yacenko/work/host_ai_subagent/colab/keepalive.py --set-url '<URL ноутбука>'
systemctl --user restart colab-agent.service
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
| `node_executable` | `/usr/bin/node22` |
| `browser_mcp_entry` | `~/tools/colab-agent/browsermcp/node_modules/@browsermcp/mcp/dist/index.js` |
| `control_port` | Локальный порт управления keepalive, по умолчанию `18090` |
| `health_url` | Адрес проверки готовности через туннель, `127.0.0.1:18081/health` |
| `check_interval` | Интервал опроса health в секундах |
| `run_cooldown` | Минимальная пауза между запусками ячейки |

## Ограничения

- Chrome должен быть запущен; если закрыть браузер, Browser MCP потеряет соединение и сессия Colab может отвалиться.
- Сессия Colab ограничена (~12 часов и простой); keepalive переподключается и перезапускает ячейку, но принудительный обрыв со стороны Google не обойти.
- После перезапуска Colab ячейка заново скачивает веса в `/content/agent` (диск Colab очищается между сессиями).
- Ноутбук с секретами лежит только локально и в приватном аккаунте Google; в git он не входит.
