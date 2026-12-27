# Control Workflow

[English](README.md) · **Русский**

Поручите задачу Codex и вернитесь к ней завтра. Панель сохраняет цель, план и
отчёт в локальных файлах. Проверку можно поручить второму агенту.
Решение о приёмке остаётся за вами.

[Попробовать без входа](#linux) · [Скачать](https://github.com/Bragaman/control-workflow/releases/latest) · [Установить](docs/guide/installation.md) · [Первая задача](docs/guide/first-task.md)

Экспериментальный выпуск · MIT · Linux x86_64 и ARM64 · macOS ARM64.
Для запуска задачи нужны вход в Codex и Herdr TUI или Core.
Поддержка Claude Code через TUI экспериментальная.

## Работа в Herdr Desktop

Выберите задачу из списка управляющего. Во вкладке исполнителя обсудите
правки, дайте команду на раскатку и закройте задачу. Затем попросите
управляющего запустить сразу `docs` и `install`. Пока обе задачи выполняются,
спросите «Помнишь, какой релиз мы раскатили последним?». Управляющий
найдёт ответ в сохранённом отчёте.

[![После закрытия release управляющий запускает docs и install в отдельных вкладках и находит версию в отчёте по release.](docs/guide/assets/workflow.ru.gif)](docs/guide/assets/workflow.ru.gif)

*Пример на тестовых данных. Интерфейс, диалог с агентами и раскатка смоделированы.*

## Linux

**Проба без входа · x86_64 · [v0.8.0](https://github.com/Bragaman/control-workflow/releases/tag/v0.8.0)**

Скачайте `control-workflow-v0.8.0-linux-x86_64.tar.gz` и `SHA256SUMS`
из этого выпуска в пустой каталог. Выполните в нём весь блок.
Если сумма не совпадёт, распаковки не будет. Установка, аккаунт, агент и
репозиторий не нужны. Каждая проба создаёт свой временный каталог и печатает его путь.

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

Последняя строка

```json
[{"active_run":null,"id":"checklist","project":"demo","status":"backlog","title":"Проверки перед выпуском"}]
```

Карточка сохранена в `backlog`, запусков нет. Для очистки проверьте напечатанный
путь и удалите только этот каталог с пробной копией. В рабочую панель задача
не переносится.

## Как устроена работа

![Вы выбираете задачу, управляющий запускает исполнителя, другой агент проверяет отчёт, вы принимаете работу.](docs/guide/assets/roles.svg)

Проект объединяет задачи. Для изменения кода панель создаёт отдельный Git worktree.
Перед приёмкой проверьте [режим Git](docs/guide/workflow.md#git) — возможны
слияние и отправка изменений в удалённый репозиторий.
Для отчёта достаточно задачи без кода. Агент получает доступ к контексту задачи
и может передавать его провайдеру.

- [Установка и проверка Codex](docs/guide/installation.md) — Herdr TUI или Core.
- [От постановки до приёмки](docs/guide/first-task.md) — пример с пятью проверками.
- [Работа с задачами](docs/guide/workflow.md) — возврат после перерыва, вопросы и Git.
- [Настройки и данные](docs/guide/settings.md) — доступ, модели и подключение к терминалу.
- [Справка](docs/guide/reference.md) — диагностика, обновление и возврат версии.

## Участие в проекте

[Первый вклад](docs/guide/reference.md#contributing) · [Сообщить об ошибке](https://github.com/Bragaman/control-workflow/issues) · [Уязвимости](docs/guide/reference.md#security)

Не публикуйте чувствительные данные. Если приватная форма недоступна,
запросите у владельца закрытый канал без описания уязвимости.

[Сайт документации](https://bragaman.github.io/control-workflow/) ·
[Исходный код](https://github.com/Bragaman/control-workflow) · [Лицензия MIT](LICENSE)
