# Команда и экземпляр панели

Если в assignment.md указана команда, используй её целиком. Вручную можно
вызывать `control-workflow` из PATH в любом каталоге. Сверь `command -v control-workflow`
и `control-workflow environment` с выбранной установкой. Учитывай явный
`--program-root` и CONTROL_WORKFLOW_PROGRAM, которые меняют выбор ресурсов.
При нескольких установках или сомнениях вызывай нужный
`/absolute/path/program/bin/control-workflow` с его параметрами.
Установка и state — разные выборы; неизвестный экземпляр уточни
до записи. Выбранные пути показывает `environment`.

Перед подкомандой: --state-root /path/state, --config /path/config.json,
--bindings-root /path/bindings. Они приоритетнее CONTROL_PLANE_STATE,
CONTROL_PLANE_CONFIG, CONTROL_PLANE_BINDINGS; CONTROL_PLANE_ROOT — прежнее имя state.

Для `hc-codex` вызови `open ID` без `--herdr-session`. Сессию задаёт `hc_session`
в `runtime.json`. В Desktop ищи `hc.space` и `hc.tab`, из консоли подключайся по
`hc.attach`. При `hc_access_denied` или `hc_unavailable` используй повтор из
`next_action` на машине исполнителя под тем же пользователем с доступом к hc. Подробности подключения
есть в [runtime-layout.md](runtime-layout.md#один-терминал-hc-в-трёх-клиентах).

Для команд legacy Herdr TUI вне его окружения укажи `--herdr-session NAME`, проверив имя
через `herdr session list`. При запрете сокета повтори ту же команду с разрешением
вне песочницы. Не подставляй HERDR_ENV и не выбирай чужой текущий workspace.

Исполнитель использует [worker.md](worker.md) выбранной установки.
Если эта версия уже целиком в окне, повторять чтение не нужно. При составлении плана читай
[planning.md](planning.md), при ошибке запуска — [recovery.md](recovery.md),
при выборе Git-режима или приёмке — [git-policy.md](git-policy.md).
