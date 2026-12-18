# Gemma 4 на Google Colab

Второй исполнитель для ведущей модели. Вместо Kaggle используется Google Colab с GPU L4 (24 ГБ), тот же MCP-процесс `host-ai-kaggle` и те же инструменты `develop_kaggle` / `audit_kaggle`. Имена `host-ai-kaggle` и службы `kaggle-devstral-tunnel` сохранены для совместимости с OpenCode, Cursor и установленным TOML.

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

1. `develop_kaggle` / `audit_kaggle` вызывает `colab/ensure.sh` (он прописан в `[wake]` установленного `developer.toml`).
2. Если `/health` на `127.0.0.1:18081` уже `200`, работа идёт сразу.
3. Иначе `ensure.sh` просит локальный keepalive-демон на `127.0.0.1:18090/restart` перезапустить ячейку Colab и ждёт `200` до 40 минут.
4. Keepalive-демон через Playwright управляет `google-chrome` с отдельным профилем: нажимает `Connect` / `Reconnect`, запускает ячейку ноутбука и периодически шевелит мышью, чтобы вкладка не считалась неактивной.
5. Ячейка Colab запускает `colab/run_server.py`: пишет `env.json` и `tunnel_key` в `/content/config`, открывает обратный SSH на `sber:18082`, скачивает `llama.cpp` и Gemma 4 `UD-Q4_K_M` (~16,95 ГБ) в `/content/agent`, поднимает `llama-server` и прокси на `8090`.
6. Через 15 минут без запросов watchdog гасит сервер; следующий вызов снова будит ячейку.

## Установка

```bash
bash scripts/install-colab.sh
```

Скрипт создаёт venv `~/tools/colab-agent`, ставит `playwright`, генерирует приватный ноутбук `~/.local/share/colab-agent/gemma-agent.ipynb` с зашитыми `env.json`, `tunnel_key` и `colab/run_server.py`, и создаёт пользовательскую службу `colab-agent.service`. Сгенерированный ноутбук содержит секреты, не коммитьте его и не делайте публичным.

Один раз нужно войти в Google в отдельном профиле Chrome:

```bash
~/tools/colab-agent/venv/bin/python /home/d.yacenko/work/host_ai_subagent/colab/keepalive.py --login
```

В открывшемся окне:
1. войти в Google;
2. открыть `https://colab.research.google.com/`;
3. `File -> Upload notebook` и выбрать `~/.local/share/colab-agent/gemma-agent.ipynb`;
4. `Runtime -> Change runtime type -> L4 GPU` (если доступна; для Gemma Q4 подойдёт и T4, но L4 быстрее);
5. скопировать URL ноутбука и закрыть окно.

Сохранить URL и запустить службу:

```bash
~/tools/colab-agent/venv/bin/python /home/d.yacenko/work/host_ai_subagent/colab/keepalive.py --set-url '<URL ноутбука>'
systemctl --user enable --now colab-agent.service
```

Проверка:

```bash
systemctl --user status colab-agent.service
~/tools/colab-agent/venv/bin/python /home/d.yacenko/work/host_ai_subagent/colab/keepalive.py --status
curl -sS -i http://127.0.0.1:18081/health
```

## Настройки

`~/.config/colab-agent/config.json`:

| Поле | Назначение |
| --- | --- |
| `notebook_url` | URL приватного Colab-ноутбука |
| `chrome_profile` | Отдельный профиль Chrome с cookie входа |
| `chrome_executable` | `/usr/bin/google-chrome` |
| `control_port` | Локальный порт управления keepalive, по умолчанию `18090` |
| `health_url` | Адрес проверки готовности через туннель, `127.0.0.1:18081/health` |
| `check_interval` | Интервал опроса страницы и health в секундах |
| `run_cooldown` | Минимальная пауза между запусками ячейки |

## Ограничения

- Сессия Colab free всё равно ограничена (~12 часов и простой); keepalive автоматически переподключается и перезапускает ячейку, но принудительный обрыв со стороны Google не обойти.
- Селекторы кнопок Colab могут меняться после обновлений UI; смотрите `journalctl --user -u colab-agent -f`.
- Ноутбук с секретами лежит только локально и в приватном аккаунте Google; в git он не входит.
- После перезапуска Colab ячейка заново скачивает веса в `/content/agent` (диск Colab очищается между сессиями).
