# Control Workflow

Give Codex a task and come back tomorrow. This local CLI keeps the goal, plan and
report in files. Ask for five checks before a release. With auto review, a second
agent checks the report. You decide when to accept it.

[Try without signing in](#try) · [Download](https://github.com/Bragaman/control-workflow/releases/latest) · [Install](docs/guide/installation.md) · [First task](docs/guide/first-task.md) · [По-русски](#ru)

Experimental · MIT · Linux x86_64 / ARM64 · macOS ARM64.
Running a task needs a signed-in Codex CLI and Herdr TUI or Core.
Claude Code via TUI is experimental. Code tasks use Git worktrees.

## RU

Поручите Codex составить пять проверок перед выпуском CLI. Завтра можно открыть
отчёт, попросить уточнить один пункт или принять работу. Цель, план и результат
останутся на диске. Даже после заключения второго агента `passed` задача остаётся
в `review` до вашего решения.

[Попробовать без входа](#try) · [Скачать](https://github.com/Bragaman/control-workflow/releases/latest) · [Установить](docs/guide/installation.md) · [Первая задача](docs/guide/first-task.md)

Для запуска нужен вход в Codex и один из двух вариантов Herdr.
Выпуск экспериментальный. Перед приёмкой задачи с кодом проверьте
[режим Git](docs/guide/workflow.md#git) — возможны слияние и push.

## Try

**Linux x86_64 · [v0.8.0](https://github.com/Bragaman/control-workflow/releases/tag/v0.8.0)**

Download `control-workflow-v0.8.0-linux-x86_64.tar.gz` and `SHA256SUMS`
from this release into an empty directory. Run the block there.
It stops on verification failure. No install, account, agent or repository needed.

Скачайте только этот архив и `SHA256SUMS` из того же выпуска в пустой каталог.
Выполните в нём весь блок. Если сумма не совпадёт, распаковки не будет.
Каждая проба создаёт свой временный каталог и печатает его путь.

```sh
(
  set -eu
  archive=control-workflow-v0.8.0-linux-x86_64.tar.gz
  awk -v file="$archive" '$2 == file' SHA256SUMS | sha256sum -c -
  demo_dir="$(mktemp -d)"
  demo_dir="$(cd "$demo_dir" && pwd)"
  echo "$demo_dir"
  mkdir "$demo_dir/program"
  tar -xzf "$archive" -C "$demo_dir/program"
  cd "$demo_dir/program"
  demo_cw() {
    ./bin/control-workflow --program-root "$PWD" \
      --state-root "$demo_dir/state" --bindings-root "$demo_dir/bindings" \
      --config "$PWD/examples/config-codex.json" "$@"
  }
  demo_cw project-create demo --name Demo
  demo_cw task-create checklist --project demo --title "Release checklist" \
    --no-code --agent-review-policy auto --task-kind planning \
    --complexity normal --acceptance "Five checks" \
    --goal "Draft five release checks. Do not run them." --compact
  demo_cw tasks --project demo
)
```

Last line / Последняя строка

```json
[{"active_run":null,"id":"checklist","project":"demo","status":"backlog","title":"Release checklist"}]
```

`backlog` means the task is saved. No agent has started (`active_run: null`).
To clean up, verify and remove only the printed demo directory.

Карточка сохранена в `backlog`, запусков нет. Для очистки проверьте напечатанный
путь и удалите только этот каталог с пробной копией. В рабочую панель задача
не переносится.

## Как устроена работа

![Вы выбираете задачу, управляющий запускает исполнителя, другой агент проверяет отчёт, вы принимаете работу.](docs/guide/assets/roles.svg)

Проект объединяет задачи. Для изменения кода панель создаёт отдельный Git worktree.
Для отчёта достаточно задачи без кода. Агент получает доступ к контексту задачи
и может передавать его провайдеру.

- [Установка и проверка Codex](docs/guide/installation.md) — Herdr TUI или Core.
- [От постановки до приёмки](docs/guide/first-task.md) — пример с пятью проверками.
- [Работа с задачами](docs/guide/workflow.md) — возврат после перерыва, вопросы и Git.
- [Настройки и данные](docs/guide/settings.md) — доступ, модели и подключение к терминалу.
- [Справка](docs/guide/reference.md) — диагностика, обновление и возврат версии.

## Contribute

[Первый вклад](docs/guide/reference.md#contributing) · [Сообщить об ошибке](https://github.com/Bragaman/control-workflow/issues) · [Уязвимости / Security](docs/guide/reference.md#security)

Keep sensitive details out of public issues. Follow the private reporting instructions under Security.

[Сайт документации](https://bragaman.github.io/control-workflow/) ·
[Исходный код](https://github.com/Bragaman/control-workflow) · [Лицензия MIT](LICENSE)
