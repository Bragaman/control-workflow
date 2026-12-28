# ![](docs/guide/assets/control.svg) Control Workflow

[![Release](https://img.shields.io/github/v/release/Bragaman/control-workflow?label=Release&color=6260ba)](https://github.com/Bragaman/control-workflow/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/Bragaman/control-workflow/rust.yml?branch=main&label=CI)](https://github.com/Bragaman/control-workflow/actions/workflows/rust.yml?query=branch%3Amain)
[![MIT](https://img.shields.io/badge/license-MIT-147c66)](LICENSE)
· [Русский](README.ru.md)

**Run Codex tasks in parallel from one chat.** Say “Start `docs` and `install`.”
One agent updates the README while the other checks the installation.

[Start with Codex](#start-with-codex) · [Try without signing in](#try) · [Download](https://github.com/Bragaman/control-workflow/releases/latest)

[![Herdr shows docs and install in separate tabs, both running.](docs/guide/assets/workflow.gif)](docs/guide/assets/workflow.gif)

*Herdr Desktop demo with test data. The interface, conversation and deployment are simulated.*

## What you can do from chat

- **Choose tasks.** Ask what’s in the backlog and start one or several by name.
- **Guide each agent.** Ask for changes in its Herdr tab. Each coding task has its own Git worktree.
- **Pick up where you left off.** [Resume a task](docs/guide/workflow.md) or ask “Which release did we deploy last?” The manager can find it in a closed task’s report. Plans and reports stay on disk.
- **Decide what to accept.** Request an independent review, then accept the work or send it back for changes.

## Start with Codex

This example uses Linux x86_64 and [Herdr Core](https://github.com/herdrdev/herdr-core#install).
Install Core and [Codex CLI](https://learn.chatgpt.com/docs/codex/cli), sign in to Codex
and check that `hc --version` and `codex --version` work.
Agents may send task context to their provider. Use test data and keep secrets out of prompts.

Download `control-workflow-v0.8.0-linux-x86_64.tar.gz` and `SHA256SUMS` from
[the official release](https://github.com/Bragaman/control-workflow/releases/tag/v0.8.0)
into an empty directory. Run this block there. It checks the archive and stops
if `~/cw-demo` already exists. Keep that folder for future sessions.

```sh
(
  set -eu
  archive=control-workflow-v0.8.0-linux-x86_64.tar.gz
  awk -v file="$archive" '$2 == file' SHA256SUMS | sha256sum -c -
  root="$HOME/cw-demo"
  mkdir "$root"
  mkdir "$root/program"
  tar -xzf "$archive" -C "$root/program"
  sed 's/herdr-codex/hc-codex/' "$root/program/examples/config-codex.json" > "$root/config.json"
  cw() {
    "$root/program/bin/control-workflow" --program-root "$root/program" \
      --state-root "$root/state" --bindings-root "$root/bindings" \
      --config "$root/config.json" "$@"
  }
  cw environment
  cw doctor
  cw skills --destination "$root/.agents/skills"
)
```

Check that all four paths point inside `cw-demo`, the adapter is `hc-codex`
and both `codex.found` and `hc.found` are `true`. If either is missing,
fix your PATH first. Start the manager from the same shell.

```sh
cd "$HOME/cw-demo" && codex
```

Trust the folder only if you recognize its contents. Send this to Codex.

```text
Reply in English. Use the control skills with this prefix from ~/cw-demo for every panel command.
./program/bin/control-workflow --program-root ./program --state-root ./state --bindings-root ./bindings --config ./config.json
Check the paths and show me the model for a normal planning task.
Create project demo and a no-code task checklist with automatic review.
Draft five CLI release checks in English, each with a pass condition.
Do not perform the checks or edit project files. Show the backlog without starting anything.
```

Check the goal and permissions. Confirm your Codex account has access to the selected model. Then say **“Start checklist.”**
Open the task tab in Herdr Desktop or ask the manager for the `hc.attach`
command. Ask for the report and review in English. Even after a passing
review, the task waits for your decision.

<a id="try" name="try"></a>

## Try without signing in on Linux x86_64

Create a task called `checklist` and see it in the backlog.
This example runs without installing the CLI, signing in or connecting
a repository. It doesn’t start an agent.

1. Download `control-workflow-v0.8.0-linux-x86_64.tar.gz` and `SHA256SUMS`
   from [v0.8.0](https://github.com/Bragaman/control-workflow/releases/tag/v0.8.0)
   into an empty directory.
2. Run the entire block in that directory. If the checksum doesn’t match,
   the script stops before extracting the archive.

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

The last line shows the task in `backlog`. The `active_run` field is
`null` because you haven’t started an agent.

```json
[{"active_run":null,"id":"checklist","project":"demo","status":"backlog","title":"Release checklist"}]
```

Each run prints the path to a new temporary directory. To clean up,
check that path and remove only that directory. The sample task stays
separate from your regular task list.

## Before you use a real project

Control Workflow is an experimental CLI for Linux x86_64, Linux ARM64 and macOS ARM64.
Codex agents need Herdr Core or Herdr TUI. Claude Code support via Herdr TUI is experimental.

Check the [Git mode](docs/guide/workflow.md#git) before accepting code.
Acceptance can merge changes into the main branch and push to the remote.

Detailed guides in Russian cover [installation](docs/guide/installation.md),
[your first task](docs/guide/first-task.md), [permissions and data handling](docs/guide/settings.md)
and [CLI commands](docs/guide/reference.md).

## Contribute

[First contribution](docs/guide/reference.md#contributing) · [Report a bug](https://github.com/Bragaman/control-workflow/issues) · [Security](docs/guide/reference.md#security)

Keep secrets and personal data out of public issues. If private vulnerability
reporting is unavailable, ask the maintainer for a private channel before
sharing details.

[Documentation](https://bragaman.github.io/control-workflow/) ·
[Source](https://github.com/Bragaman/control-workflow) · [MIT license](LICENSE)
