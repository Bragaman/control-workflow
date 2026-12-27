# Control Workflow

**English** · [Русский](README.ru.md)

Give Codex a task and come back tomorrow. This local CLI saves the goal, plan
and report in files. A second agent can review the work. You decide when to accept it.

[Try without signing in](#try) · [Download](https://github.com/Bragaman/control-workflow/releases/latest) · [Install](docs/guide/installation.md) · [First task](docs/guide/first-task.md)

Experimental · MIT · Linux x86_64 / ARM64 · macOS ARM64.
Running a task needs a signed-in Codex CLI and Herdr TUI or Core.
Claude Code via TUI is experimental. The detailed guides are in Russian.

## Working in Herdr Desktop

Choose a task from the manager’s list. In the worker’s tab, request
changes, approve the rollout and close the task. Then ask the manager
to start `docs` and `install` together. While both run, ask “Which release
did we deploy last?” The manager finds the answer in the saved report.

[![After you close release, the manager starts docs and install in separate tabs and looks up the last deployed version in the release report.](docs/guide/assets/workflow.gif)](docs/guide/assets/workflow.gif)

*Illustration with test data. The interface, agent conversation and deployment are simulated.*

## Try

**Linux x86_64 · [v0.8.0](https://github.com/Bragaman/control-workflow/releases/tag/v0.8.0)**

Download `control-workflow-v0.8.0-linux-x86_64.tar.gz` and `SHA256SUMS`
from this release into an empty directory. Run the entire block there.
It stops on verification failure. No install, account, agent or repository needed.
Each trial prints the path to its own temporary directory.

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

Last line

```json
[{"active_run":null,"id":"checklist","project":"demo","status":"backlog","title":"Release checklist"}]
```

The task is saved in `backlog`. No agent has started (`active_run: null`).
To clean up, verify and remove only the printed demo directory.
A regular installation uses its own task list.

## How it works

**You** choose a task → **the manager** opens a terminal → **the worker**
saves a report → **a reviewer** checks it → **you** accept it or ask for changes.

Code tasks use separate Git worktrees. Before accepting one, check the
[Git mode](docs/guide/workflow.md#git). Completion can merge and push changes.
An agent can send task context to its provider. Check [permissions and data](docs/guide/settings.md)
before giving it access.

- [Set up Codex](docs/guide/installation.md) with Herdr TUI or Herdr Core.
- [Run your first task](docs/guide/first-task.md) and review the release checklist.
- [Resume work](docs/guide/workflow.md) or [troubleshoot the CLI](docs/guide/reference.md).

## Contribute

[First contribution](docs/guide/reference.md#contributing) · [Report a bug](https://github.com/Bragaman/control-workflow/issues) · [Security](docs/guide/reference.md#security)

Keep sensitive details out of public issues. If private reporting is unavailable,
ask the maintainer for a private channel without describing the vulnerability.

[Documentation](https://bragaman.github.io/control-workflow/) ·
[Source](https://github.com/Bragaman/control-workflow) · [MIT license](LICENSE)
