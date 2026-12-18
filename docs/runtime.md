# Что сейчас запущено

Состояние на 18 декабря 2026. Процессы MCP для Cursor стартуют на ноутбуке. До моделей они доходят через постоянные пользовательские службы SSH.

| Служба на ноутбуке | Местный адрес | Куда ведёт |
| --- | --- | --- |
| `laa-md-tunnel` | `127.0.0.1:18080` | llama Qwen на `host`, `127.0.0.1:18080` |
| `laa-md-tunnel` | `127.0.0.1:18101` | worker стенда на `host` |
| `kaggle-devstral-tunnel` | `127.0.0.1:18081` | `sber`, `127.0.0.1:18082` |

Обе службы включены в `default.target` и перезапускаются сами. Пример второй: `examples/kaggle-devstral-tunnel.service`. На `host` включены и были активны `llama-qwen4`, `llama-bridge-local-ui`, `llama-bridge-local-ai-agent`, `laa-local-ui-tls-relay`, `laa-web-demo-lan`.

`llama-qwen4` слушает только `127.0.0.1:18080`. Пока этой службой занят порт, ручной `start-qwen4-35b.sh` не используется. Управление: `systemctl restart|stop|status llama-qwen4` на `host`.

На `sber` порт `18082` слушает только пока жива сессия Kaggle: ядро открывает туда обратный SSH со своим прокси. Когда сессия погасла, местный `127.0.0.1:18081` на ноутбуке по-прежнему принимает соединение, а дальний конец его обрывает.

| Инструмент | Каталог | Модель |
| --- | --- | --- |
| `develop` | `~/tools/host-ai-developer` | Qwen4-35B-A3B, контекст 65 536 |
| `develop_kaggle` | `~/tools/host-ai-kaggle` | Gemma-4-26B-A4B (MoE, Google Colab), контекст 32 768 |

Рабочая папка в TOML не записана. Cursor передаёт её аргументом `--workspace`. Секреты в эти файлы не входят.

## OpenCode

Для локальной проверки делегирования оба сервера запускаются из OpenCode через `~/.config/opencode/opencode.json`. Процесс получает текущий проект через `$(pwd)` и вызывает установленные `~/tools/...`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "host-ai-developer": {
        "type": "local",
        "command": ["/bin/sh", "-c", "exec \"$HOME/tools/host-ai-developer/venv/bin/host-ai-developer\" --config \"$HOME/tools/host-ai-developer/developer.toml\" --workspace \"$(pwd)\""]
      },
      "host-ai-kaggle": {
        "type": "local",
        "command": ["/bin/sh", "-c", "exec \"$HOME/tools/host-ai-kaggle/venv/bin/host-ai-developer\" --config \"$HOME/tools/host-ai-kaggle/developer.toml\" --workspace \"$(pwd)\""],
        "timeout": { "execution": 2600000 }
      }
    }
  }
}
```

Проверка подключения: `opencode mcp list`. В сеансе доступны `developer_status`, `develop`, `audit` плюс `develop_kaggle`, `audit_kaggle`. `audit` — только чтение и поиск: изменяющие инструменты скрыты, попытка вызвать их возвращает `read_only_mode`. Запуск проверок в режиме аудита тоже недоступен.
