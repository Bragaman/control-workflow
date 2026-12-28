# ![](docs/guide/assets/control.svg) Control Workflow

[![Release](https://img.shields.io/github/v/release/Bragaman/control-workflow?label=Release&color=6260ba)](https://github.com/Bragaman/control-workflow/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/Bragaman/control-workflow/rust.yml?branch=main&label=CI)](https://github.com/Bragaman/control-workflow/actions/workflows/rust.yml?query=branch%3Amain)
[![MIT](https://img.shields.io/badge/license-MIT-147c66)](LICENSE)
· [English](README.md)

**Запускайте задачи Codex параллельно из одного чата.** Скажите «Запусти `docs` и `install`».
Один агент обновит README, пока другой проверяет установку.

[Начать с Codex](#codex) · [Проба без входа](#linux) · [Скачать](https://github.com/Bragaman/control-workflow/releases/latest)

[![В Herdr открыты вкладки docs и install. Обе задачи в статусе running.](docs/guide/assets/workflow.ru.gif)](docs/guide/assets/workflow.ru.gif)

*Пример в Herdr Desktop на тестовых данных. Интерфейс, диалог и раскатка смоделированы.*

## Что можно делать из чата

- **Выбирать задачи.** Узнайте, что есть в очереди, и запустите одну или несколько задач по имени.
- **Обсуждать правки.** У каждого агента своя вкладка в Herdr. Для каждой задачи с кодом панель создаёт отдельную рабочую копию Git (worktree).
- **[Продолжать после перерыва](docs/guide/workflow.md).** Спросите «Какой релиз мы раскатили последним?» Управляющий найдёт версию в отчёте по закрытой задаче. Планы и отчёты хранятся на диске.
- **Принимать работу.** Запросите независимую проверку, затем решите, принять результат или вернуть его на доработку.

<a id="codex" name="codex"></a>

## Первая задача с Codex

[Настройте Codex как управляющего](docs/guide/installation.md) и попросите его
[создать задачу `checklist`](docs/guide/first-task.md). Цель — составить
список из пяти проверок перед выпуском, не меняя файлы проекта.

Спросите «Какие задачи есть?». Когда будете готовы, напишите «Запусти `checklist`».
Во вкладке задачи посмотрите список. Если непонятно, какой результат считать
успешным, попросите исполнителя добавить пример.

<a id="linux" name="linux"></a>

## Попробовать без входа на Linux x86_64

Создайте задачу `checklist` и посмотрите, как она выглядит в очереди.
Устанавливать программу, входить в аккаунт и подключать репозиторий
не придётся. Исполнитель в этом примере не запускается.

1. Из [выпуска v0.8.0](https://github.com/Bragaman/control-workflow/releases/tag/v0.8.0)
   скачайте `control-workflow-v0.8.0-linux-x86_64.tar.gz` и `SHA256SUMS`
   в пустой каталог.
2. Выполните в нём весь блок. Если контрольная сумма не совпадёт, выполнение
   остановится до распаковки.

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
  demo_cw task-create checklist --project demo --title "Проверки перед выпуском" \
    --no-code --agent-review-policy auto --task-kind planning \
    --complexity normal --acceptance "Пять проверок" \
    --goal "Опиши пять проверок перед выпуском. Ничего не запускай." --compact
  demo_cw tasks --project demo
)
```

В последней строке вы увидите задачу в очереди (`backlog`).
Поле `active_run` равно `null`, потому что вы ещё не запускали исполнителя.

```json
[{"active_run":null,"id":"checklist","project":"demo","status":"backlog","title":"Проверки перед выпуском"}]
```

Каждый запуск примера печатает путь к новому временному каталогу.
Когда закончите, проверьте путь и удалите только этот каталог.
В рабочей панели пробная задача не появится.

## Перед работой с проектом

Control Workflow — экспериментальная утилита командной строки для Linux x86_64, Linux ARM64 и macOS ARM64.
Для запуска агентов нужны Herdr TUI или Core и вход в Codex CLI.
Поддержка Claude Code через Herdr TUI экспериментальная.

Агент может передавать контекст задачи своему провайдеру.
[Проверьте права доступа и настройки](docs/guide/settings.md).
Перед приёмкой кода проверьте [режим Git](docs/guide/workflow.md#git).
Панель может влить изменения в основную ветку и отправить их на сервер.

[От постановки до приёмки](docs/guide/assets/roles.svg) · [Справка по командам](docs/guide/reference.md)

## Участие в проекте

[Первый вклад](docs/guide/reference.md#contributing) · [Сообщить об ошибке](https://github.com/Bragaman/control-workflow/issues) · [Уязвимости](docs/guide/reference.md#security)

Не публикуйте секреты и личные данные в GitHub Issues. Если форма для
закрытого сообщения об уязвимости недоступна, попросите владельца проекта
о приватном канале связи. Подробности передайте там.

[Сайт документации](https://bragaman.github.io/control-workflow/) ·
[Исходный код](https://github.com/Bragaman/control-workflow) · [Лицензия MIT](LICENSE)
