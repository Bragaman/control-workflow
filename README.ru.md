# Control Workflow

[English](README.md) · **Русский**

**Запускайте задачи Codex параллельно из одного чата.**
Скажите управляющему «Запусти `docs` и `install`». У каждого исполнителя
будет своя вкладка в Herdr, где можно обсудить правки. Control Workflow
сохраняет цель, план и отчёт каждой задачи на диске.

[Проба без входа на Linux x86_64](#linux) · [Скачать](https://github.com/Bragaman/control-workflow/releases/latest) · [Установить](docs/guide/installation.md) · [Первая задача](docs/guide/first-task.md)

Экспериментальная утилита командной строки для Linux x86_64, Linux ARM64 и macOS ARM64.
Для запуска агентов нужны Herdr TUI или Core и вход в Codex CLI.

**«Какой релиз мы раскатили последним?»** Пока один агент обновляет README,
а другой проверяет установку, управляющий найдёт версию в отчёте по закрытой задаче.

[![После закрытия release управляющий запускает docs и install в отдельных вкладках и находит версию в отчёте по release.](docs/guide/assets/workflow.ru.gif)](docs/guide/assets/workflow.ru.gif)

*Пример в Herdr Desktop на тестовых данных. Интерфейс, диалог и раскатка смоделированы.*

## Первая задача с агентом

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

## Как устроена работа

![Вы выбираете задачу, управляющий запускает исполнителя, другой агент проверяет отчёт, вы принимаете работу.](docs/guide/assets/roles.svg)

- **Очередь.** Попросите управляющего записать задачи проекта. Он запустит
  только те, которые вы выберете.
- **Проверка.** Если включено независимое ревью, работу проверит другой агент.
  Даже после успешного ревью вы решаете, принять результат или попросить правки.
- **Код.** Для каждой задачи с кодом панель создаёт отдельную рабочую копию Git
  (worktree). Перед приёмкой проверьте [режим Git](docs/guide/workflow.md#git).
  Панель может влить изменения в основную ветку и отправить их на сервер.

Агент может передавать контекст задачи своему провайдеру.
[Проверьте права доступа и настройки](docs/guide/settings.md).
Поддержка Claude Code через Herdr TUI экспериментальная.

[Как продолжить работу после перерыва](docs/guide/workflow.md) · [Справка по командам](docs/guide/reference.md)

## Участие в проекте

[Первый вклад](docs/guide/reference.md#contributing) · [Сообщить об ошибке](https://github.com/Bragaman/control-workflow/issues) · [Уязвимости](docs/guide/reference.md#security)

Не публикуйте секреты и личные данные в GitHub Issues. Если форма для
закрытого сообщения об уязвимости недоступна, попросите владельца проекта
о приватном канале связи. Подробности передайте там.

[Сайт документации](https://bragaman.github.io/control-workflow/) ·
[Исходный код](https://github.com/Bragaman/control-workflow) · [Лицензия MIT](LICENSE)
