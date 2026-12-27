# Установка

Чтобы увидеть задачу без входа, достаточно [пробы из архива](../../README.ru.md#linux).
Здесь вы установите панель для работы с агентом. Выполняйте команды в одной
оболочке на машине исполнителя. Понадобится Git для задач с кодом.
Готовый CLI работает без Python и Rust. Для скрипта ретроспективы
`scripts/agent-retro.py` нужен Python 3.10+.

## 1. Выберите один маршрут

Установите [Codex CLI](https://learn.chatgpt.com/docs/codex/cli), войдите
и убедитесь, что можете открыть интерактивную сессию. Выберите один терминал.

| Маршрут | Что установить и проверить | Значение adapter |
| --- | --- | --- |
| Herdr TUI | [Herdr](https://herdr.dev/docs/install/), `herdr --version` | `herdr-codex` |
| Herdr Core | [Herdr Core](https://github.com/herdrdev/herdr-core#install), `hc --version` | `hc-codex` |

Для экспериментального [Claude Code](https://code.claude.com/docs/en/overview)
нужны TUI, адаптер `herdr-claude`, модели Claude и навыки в `.claude/skills`.
Дальнейшие команды рассчитаны на Codex.

## 2. Установите панель

Для первой установки выберите архив или сборку из исходников. Проверьте, что
каталог CW_PROGRAM новый и находится вне исходников и данных панели.

### Из архива

Со страницы [Releases](https://github.com/Bragaman/control-workflow/releases) скачайте
архив для своей платформы и файл SHA256SUMS. В каталоге загрузки проверьте суммы:

На Linux в пустом каталоге с одним архивом и SHA256SUMS

```sh
sha256sum -c SHA256SUMS --ignore-missing
```

На macOS замените значение `CW_ARCHIVE` именем скачанного архива.

```sh
CW_ARCHIVE="control-workflow-vX.Y.Z-macos-aarch64.tar.gz"
grep "  $CW_ARCHIVE$" SHA256SUMS | shasum -a 256 -c -
```

Дождитесь `OK` для своего архива. Скачивайте архив и суммы из официального
репозитория. Если проверка не прошла, остановитесь. Распакуйте архив в новый
каталог, перейдите в него и выполните команду рядом с папкой bin.

```sh
export CW_PROGRAM="$HOME/.local/share/control-workflow/program"
./bin/control-workflow install --prefix "$CW_PROGRAM"
```

Пакеты macOS без подписи и нотариального заверения. Gatekeeper может заблокировать запуск.

### Из исходников

Для сборки из исходников установите Rust 1.91.0 и linker платформы, затем из checkout:

```sh
export CW_PROGRAM="$HOME/.local/share/control-workflow/program"
./scripts/install.sh --prefix "$CW_PROGRAM"
```

### Проверьте путь

Оба способа создают ссылку `~/.local/bin/control-workflow` без sudo. Если
`path.active` равен false, поставьте каталог первым в PATH. Например, для sh,
bash и zsh выполните первую строку и при желании сохраните её в профиле оболочки.

```sh
export PATH="$HOME/.local/bin:$PATH"
command -v control-workflow
control-workflow environment
```

Сверьте program_root с CW_PROGRAM до дальнейших команд. Чужой файл или ссылка
остановят установку. Для второй программы передайте `--bin-dir DIR` и выберите
этот каталог в PATH или используйте `--no-path` и полный путь. Старым выпускам
без этих параметров нужен явный путь к бинарнику.

## 3. Подготовьте управляющего

Выберите каталог и файл конфигурации. Для отдельного экземпляра задайте также
[свои пути state и bindings](settings.md) и сверяйте их перед записью.

```sh
export CW_MANAGER="$HOME/control-workflow-manager"
export CW_CONFIG="$HOME/.config/control-workflow/config.json"
mkdir -p "$CW_MANAGER" "$(dirname "$CW_CONFIG")"
if [ -e "$CW_CONFIG" ] || [ -L "$CW_CONFIG" ]; then
  echo "Файл или ссылка уже есть. Проверьте $CW_CONFIG"
else
  (set -C && cat "$CW_PROGRAM/examples/config-codex.json" > "$CW_CONFIG")
fi
```

Если файл уже есть, изучите его и сохраните копию перед правками. Для другого
экземпляра можно выбрать новый путь. Новый пример настроен на TUI.
Для Core поменяйте только значение `adapter` на `hc-codex`. Для этого шага
не нужны параметры сессии.

```sh
control-workflow --config "$CW_CONFIG" environment
```

Сверьте программу, config, state, bindings, адаптер и доступность выбранной
модели в Codex. Команда doctor проверяет запись и может создать каталоги.

```sh
control-workflow --config "$CW_CONFIG" doctor
```

Даже при коде выхода 0 проверьте `codex.found` и одно из полей
`herdr.found` (TUI) или `hc.found` (Core). Оба должны быть `true`.
Для кода нужно ещё `git.found=true`. Если видите `false`,
[проверьте зависимости](reference.md) и повторите doctor.
Затем подключите навыки и убедитесь, что после старта управляющий видит их.

```sh
control-workflow --config "$CW_CONFIG" skills --destination "$CW_MANAGER/.agents/skills"
```

## 4. Запустите управляющего

### Herdr TUI

```sh
cd "$CW_MANAGER" && herdr --session control-workflow
```

В открывшейся оболочке запустите `codex`. Передайте управляющему сообщение,
подставив реальные пути из environment.

```text
Управляй экземпляром /path/to/program/bin/control-workflow
с --state-root /path/to/state --bindings-root /path/to/bindings
--config /path/to/config.json --herdr-session control-workflow.
Покажи задачи. Ничего не запускай.
```

### Herdr Core

```sh
cd "$CW_MANAGER" && codex
```

Передайте реальные пути без `--herdr-session`. Сессию Core задаёт
[hc_session в bindings](settings.md).

```text
Управляй экземпляром /path/to/program/bin/control-workflow
с --state-root /path/to/state --bindings-root /path/to/bindings
--config /path/to/config.json. Используй hc-codex.
Покажи задачи. Ничего не запускай.
```

Теперь можно [создать первую задачу](first-task.md).
