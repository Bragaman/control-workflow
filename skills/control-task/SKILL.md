---
name: control-task
description: Создать или изменить задачу контрольной панели, критерии, зависимости и приёмщика.
---

Если контракт экземпляра ещё не прочитан, читай
[control-entry.md](../../docs/control-entry.md).
Для создания нужны проект, цель и проверяемые критерии. Цель описывает
нужный результат, критерии — наблюдаемые условия его приёмки, план — шаги.
Каждое требование записывай в одном месте, в остальных ссылайся на него.
Уточни пробелы, влияющие на цель или критерии, одним сообщением. До передачи
работы сохрани новый план или изменения по [planning.md](../../docs/planning.md).

В `task-create` и `task-set` сохрани отдельно от своей формулировки цели
короткую цитату запроса или ссылку на него в `--request`, допущения в
`--assumptions` и ожидаемый результат для пользователя в `--expected-result`
(например, только макет, план внедрения или работающая версия на staging).
Используй только известные сведения. Исключи полные чаты, секреты и лишние
персональные данные. В MCP эти поля называются `request`, `assumptions`,
`expected_result`. Все три необязательны. В `task-set` пропуск сохраняет
прежнее значение, пустая строка удаляет его. Поля попадут в задание нового
запуска и в снимок шаблона при создании расписания.

Тип, сложность и именованный профиль выбери по [task-profile.md](../../docs/task-profile.md).
Используй команду выбранного экземпляра по control-entry.md с его state/config/bindings;
ниже `control-workflow` обозначает эту команду со всеми глобальными параметрами:

```sh
control-workflow task-create TASK --project PROJECT --title 'Название' --goal 'Цель' --acceptance 'Критерии' --code --task-kind implementation --complexity normal --profile PROFILE --agent-review-policy auto --compact
```

Создание не запускает исполнителя. Для запуска используй control-start.
Код — --code и [git-policy.md](../../docs/git-policy.md), чтение и готовые настройки —
--no-code. --repo переопределяет репозитории проекта, --depends задаёт зависимости.
По умолчанию приёмщик user и ревью auto. Делегирование, исключения manual/off и смену
политики согласуй отдельно. Сверь выбор в ответе, включая model_selection.source.
Местные ограничения task_policy показывает environment.

`task-set ID --goal '…' --acceptance '…' --status ready --compact` сохраняет
пропущенные параметры. --profile auto возвращает выбор по правилам, если разрешён.
Для running/blocked используй progress, [questions.md](../../docs/questions.md)
и [recovery.md](../../docs/recovery.md) для interrupt. Для замены зависимости в очереди
сверь `show tasks ID`, затем отдельно `task-set ID --replace-dependency OLD=NEW`.
Полная запись доступна без --compact или через show.
