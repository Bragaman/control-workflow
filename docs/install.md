# Установка и обновление

Нужны Linux x86_64/ARM64 или macOS ARM64 (Apple Silicon), herdr и авторизованный
CLI агента; для задач с кодом — Git. macOS Intel не поддерживается.
Для сборки из исходников нужны Rust 1.91.0 и linker платформы. Готовый CLI
работает без Python и Rust toolchain. Для [ретроспективы](rust.md#ретроспектива)
требуется Python 3.10+.
Программа, herdr и CLI агента работают на одной машине. Границы проверенной
поддержки перечислены в [матрице](compatibility.md).

## Зависимости

Установи [herdr](https://herdr.dev/docs/install/) и CLI выбранного агента:
[Codex](https://learn.chatgpt.com/docs/codex/cli) или
[Claude Code](https://code.claude.com/docs/en/overview). Пройди штатный вход
и проверь интерактивный запуск клиента. Обе команды должны быть доступны в PATH;
credentials остаются в хранилище провайдера вне state панели.

## Новый экземпляр с Codex

Выбирай prefix вне исходников, ресурсов, state, bindings и файла config.
Каталог другой программы и symlink в управляемой установке отклоняются.
Поставка содержит manifest с SHA-256 для проверки управляемых файлов.

Скачай архив для своей платформы и SHA256SUMS со страницы [Releases](https://github.com/Bragaman/control-workflow/releases). Названия содержат версию и платформу: linux-x86_64, linux-aarch64 или macos-aarch64. Например, для Linux x86_64 (на macOS замени имя архива на `macos-aarch64`):

```sh
export CW_VERSION=vX.Y.Z  # подставь тег выбранного выпуска
export CW_ARCHIVE="control-workflow-$CW_VERSION-linux-x86_64.tar.gz"
curl -fLO "https://github.com/Bragaman/control-workflow/releases/download/$CW_VERSION/$CW_ARCHIVE"
curl -fLO "https://github.com/Bragaman/control-workflow/releases/download/$CW_VERSION/SHA256SUMS"
# Выполняй в каталоге с обоими файлами; работает и на macOS.
grep "  $CW_ARCHIVE$" SHA256SUMS | shasum -a 256 -c -
mkdir -p control-workflow-download
tar -xzf "$CW_ARCHIVE" -C control-workflow-download
export CW_PROGRAM="$HOME/.local/share/control-workflow/program"
./control-workflow-download/bin/control-workflow install --prefix "$CW_PROGRAM"
```

Проверяй успешный результат `OK` до распаковки; сумма обнаруживает повреждение, но сама по себе не подтверждает авторство. Пакеты macOS не подписаны и не notarized: Gatekeeper может заблокировать запуск; разрешай запуск только после проверки источника и по настройкам своей системы.

Для установки из исходников вместо загрузки выполни из checkout:

```sh
export CW_PROGRAM="$HOME/.local/share/control-workflow/program"
./scripts/install.sh --prefix "$CW_PROGRAM"
```

### Команда в PATH

Оба установщика создают ссылку `~/.local/bin/control-workflow` на
`$CW_PROGRAM/bin/control-workflow`. Права sudo не нужны. Профиль оболочки остаётся
без изменений. Пакет для распространения (`package`) ссылку не создаёт.
Старые выпуски без `--bin-dir` вызывай полным путём до перехода на новую версию.

Проверь в JSON поле `path.active`. Если оно равно false, `path.resolved`
покажет другую команду или null, а `path.hint` — как поставить каталог первым.
Для sh, bash и zsh с обычным каталогом подойдёт такой вызов.

```sh
export PATH="$HOME/.local/bin:$PATH"
command -v control-workflow
control-workflow environment
```

Для новых сеансов добавь export в свой профиль. Проверь также aliases и функции
оболочки. Сверь program_root с физическим путём CW_PROGRAM. При расхождении
используй явный путь и проверь [выбор ресурсов](control-entry.md).
Одна ссылка выбирает программу. State, config и bindings указывай для каждого
экземпляра отдельно.

Свою ссылку на тот же бинарник можно использовать повторно. При чужом файле или
ссылке установщик остановится до замены. В обоих вариантах установки после prefix
можно передать `--bin-dir "$HOME/other-bin"` и добавить этот каталог в PATH или
`--no-path` для вызова по полному пути. Ранее созданные ссылки сохраняются.
Повторяя install, передай тот же каталог. update сохраняет ссылки на prefix.

### Выбор экземпляра

В той же оболочке выбери новые каталоги экземпляра:

```sh
export CW_STATE="$HOME/.local/state/control-workflow-demo"
export CW_BINDINGS="$HOME/.local/state/control-workflow-demo-bindings"
export CW_CONFIG="$HOME/.config/control-workflow-demo/config.json"
export CW_MANAGER="$HOME/control-workflow-manager-demo"
mkdir -p "$(dirname "$CW_CONFIG")" "$CW_MANAGER"
cp "$CW_PROGRAM/examples/config-codex.json" "$CW_CONFIG"
control-workflow --state-root "$CW_STATE" --bindings-root "$CW_BINDINGS" --config "$CW_CONFIG" doctor
control-workflow --state-root "$CW_STATE" --bindings-root "$CW_BINDINGS" --config "$CW_CONFIG" environment
```

Проверь выбранные пути в environment. В doctor ожидаются herdr.found и codex.found со значением true;
для задач с кодом — также git.found=true. Doctor создаёт
state и bindings и проверяет запись временным файлом; без --herdr-session он
не обращается к серверу. Он не проверяет авторизацию или доступность модели.
Пример config-codex подключает встроенную политику моделей.
Выбор профиля и миграция старого config описаны в [model-policy.md](model-policy.md).
Пример Claude сохраняет прежний model=default; для него подготовь политику с моделями Claude.

По поручению пользователя подключи скиллы управляющего выбранной установки:

```sh
control-workflow skills --destination "$CW_MANAGER/.agents/skills"
control-workflow skills --destination "$CW_MANAGER/.agents/skills" --action check
```

[Codex обнаруживает .agents/skills и следует symlink](https://learn.chatgpt.com/docs/build-skills).
После обновления с добавленными скиллами повтори команду `skills --destination` для каждого каталога: она добавит недостающие ссылки.
Для Claude используй .claude/skills в каталоге управляющего и пример
config-claude.json: [инструкция Claude Code](https://code.claude.com/docs/en/skills).
Установщик не перезаписывает AGENTS.md и CLAUDE.md; чужие файлы или ссылки
блокируют операцию. При чтении ссылок из SKILL.md разрешай их относительно
физического исходника после разрешения symlink.

Создай именованную сессию herdr из каталога управляющего:

```sh
cd "$CW_MANAGER"
herdr --session control-workflow-demo
```

Это интерактивная команда: в herdr 0.9.3 она создаёт сессию, если её ещё нет,
или подключается к существующей. Синтаксис описан в
[CLI herdr](https://herdr.dev/docs/cli-reference/).
В открывшейся оболочке запусти codex из каталога управляющего и отправь запрос,
заменив все /absolute/path реальными абсолютными путями из environment:

```text
Управляй экземпляром control-workflow:
программа /absolute/path/program/bin/control-workflow,
--state-root /absolute/path/state,
--bindings-root /absolute/path/bindings,
--config /absolute/path/config.json,
--herdr-session control-workflow-demo.
Прочитай /absolute/path/program/docs/control-entry.md.
Используй $control-list и покажи задачи. Новые задачи пока не запускай.
```

Скилл не выбирает экземпляр. Управляющий использует переданную команду
и параметры перед каждой подкомандой. Проверить имя сессии можно
через herdr session list; явный --herdr-session нужен при вызове вне herdr.
Если скиллы не появились, перезапусти Codex. Абсолютный путь к SKILL.md позволяет
прочитать инструкцию вручную, но не регистрирует команду.

Далее выполни [синтетический цикл](../examples/task.md) в выбранном экземпляре.

## Обновление

Проверяйте установленную сборку командой `control-workflow --version`.
После номера показаны Git commit и источник. Метка `release` означает сборку из
чистого дерева с проверенным тегом версии, `checkout` — сборку из Git без режима
выпуска. Суффикс `-dirty` указывает на локальные изменения или неподтверждённую
чистоту дерева. Если Git недоступен, источник и commit обозначены как unknown.
Команды `environment`, `doctor`, `update --check` и новый манифест установки
содержат объект `build` с полями version, source, commit и dirty. В отсутствие
Git последние два поля равны null. Сверяйте commit с тегом и проверяйте суммы
пакета отдельно. Источник сборки сам по себе не подтверждает её подлинность.

Перед переключением остановите новые запуски, дождитесь завершения команд запуска
и приёмки и текущего хода каждого исполнителя. Уже запущенный процесс продолжает
работать со старым бинарником; документы и навыки доступны по прежнему пути и
заменятся при установке. State, config и bindings не меняются. Установщик
проверяет прежние управляемые файлы, отказывает при ручных изменениях или чужих
файлах. На время установки prefix блокируется. Не запускайте одновременно
старый установщик. До замены запишите версию и commit, проверьте доступность
совместимого прежнего выпуска или его исходников.

Установщик готовит программу рядом с prefix и атомарно меняет каталоги местами.
После обмена удаляет прежнюю программу. Нужна поддержка обмена каталогов
файловой системой. При отказе обмена prefix остаётся прежним. Старые
`.workflow-backup-*` не удаляются. Для перехода со старого выпуска используйте
новый установщик из checkout или пакета. У старых версий свои правила хранения копий.

Версию, в которой команды `update` ещё нет, нужно один раз обновить прежним
способом: скачать и проверить поставку, распаковать её вне prefix и вызвать её
`bin/control-workflow install --prefix "$CW_PROGRAM"`. Для исходников сначала
соберите бинарник и вызывайте install из checkout вне prefix. После этого доступно
штатное обновление из GitHub. Не запускайте установщик из заменяемого каталога.

### Из локальных исходников

В checkout на Linux или macOS с Rust 1.91.0 и linker обновите выбранный prefix
одной командой (пути в примере замените своими):

```sh
/path/to/control-workflow/scripts/install.sh --prefix "$CW_PROGRAM"
```

Скрипт собирает текущее содержимое checkout через `cargo build --locked --release`
для host target и передаёт установку штатному `install`. Он не выполняет `git pull`,
`reset` или `checkout` и не требует опубликованного release. При ошибке сборки
установленная программа не меняется. Сборка может потребовать доступ к реестру
Cargo, если зависимости отсутствуют локально. Относительный prefix разрешается
от каталога вызова. Это также способ однократно перейти на версию с `update`.

### Из GitHub Releases

Для уже установленной версии с командой `update` на той же машине выполните:

```sh
control-workflow update --check  # текущая и последняя стабильная версия
control-workflow update
# При необходимости выбрать конкретный release:
control-workflow update --version vX.Y.Z
```

Команда определяет prefix по собственному бинарнику. Нужны `curl`, `gzip`, HTTPS и
доступ к GitHub Releases; GitHub API сообщает последний стабильный выпуск. Можно
указать конкретный опубликованный tag (в том числе `vX.Y.Z-rc.N`). Вывод JSON
содержит версию, платформу и результат. При замене в `installation` видны путь установки и сборка. Одинаковая
версия даёт `unchanged` даже для локальной сборки. Флаг --check возвращает сведения без установки. Для предварительного
выбора конкретной версии используйте вместе `--check --version vX.Y.Z`.
Для перехода с checkout на release с тем же номером выполните установку из проверенного распакованного пакета вне prefix по переходному порядку выше.
Проверка суммы обнаруживает повреждение передачи, но сумма и архив получены из
одного источника и не подтверждают авторство. Выпуски macOS не подписаны и не
notarized. Поддержка ограничена Linux x86_64/ARM64 и macOS ARM64.

### Восстановление

В том же безопасном окне проверьте фактический `"$CW_PROGRAM/bin/control-workflow" --version`
и `environment`. Ошибка очистки или создания ссылки возможна уже после замены.
Если после обмена прежние файлы отличаются от проверенных, программа сообщит
путь к ним и оставит их для ручного разбора.
Повторите install из внешнего каталога с доступным `--bin-dir`, если нужна ссылка.
После аварии проверьте соседние `.workflow-stage-*` и `.workflow-update-*`.
Они могут быть неполными. Удаляйте только опознанные остатки завершённой операции
после проверки prefix. Повторный запуск их не использует и не очищает.

Для возврата сверяйте совместимость данных и версию. Если текущая программа
исправна, подставьте ранее записанный тег и выполните

```sh
"$CW_PROGRAM/bin/control-workflow" update --version vX.Y.Z
"$CW_PROGRAM/bin/control-workflow" --version
```

Если загрузка или проверка суммы не прошла, установленная программа остаётся.
Используйте проверенный архив и SHA256SUMS из доверенного источника либо
соберите нужный commit вне prefix. При повреждении prefix установите программу
в **новый** каталог, вызовите её по полному пути и проверьте `environment` с теми же
параметрами. Чужие файлы сначала разберите вручную. Для возврата старого
установщика без копирования прежней программы тоже используйте новый каталог.
Не восстанавливайте поверх работающего state. Если нет доверенного пакета
или исходников, остановитесь до их получения.

Снять только свои ссылки на скиллы: control-workflow skills --destination /path/skills
--action remove. Чужие файлы и ссылки блокируют операцию до изменений.
Перенос программы в другой prefix требует снять прежние подключения и
подключить новые. Ветки задач и их артефакты при этом сохраняются отдельно.

## Вызов скиллов

Вызывай нужный скилл явно: в Codex — $control-list, в Claude Code — /control-list.
Обычные запросы тоже поддерживаются. Явное имя не убирает каталог скиллов
из контекста. Скилл выбирает инструкцию, а экземпляр
задают путь программы и параметры: [control-entry.md](control-entry.md).
Ссылки внутри скилла читай по их условиям; уже известный контракт повторно
нужен только при смене экземпляра или восстановлении контекста.
