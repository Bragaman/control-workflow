# Control Workflow

**English** · [Русский](README.ru.md)

**Run Codex tasks in parallel from one chat.**
Tell the manager “Start `docs` and `install`.” Each agent gets its own Herdr
tab where you can ask for changes. Control Workflow saves each task’s goal,
plan and report on disk.

[Try without signing in on Linux x86_64](#try) · [Download](https://github.com/Bragaman/control-workflow/releases/latest) · [Install](docs/guide/installation.md) · [First task](docs/guide/first-task.md)

Experimental CLI for Linux x86_64, Linux ARM64 and macOS ARM64.
To run agents, install Herdr TUI or Herdr Core and sign in to Codex CLI.

**“Which release did we deploy last?”** Ask the manager while one agent
updates the README and another tests the installer. The manager looks up
the version in the completed task’s report.

[![After you close release, the manager starts docs and install in separate tabs and looks up the last deployed version in the release report.](docs/guide/assets/workflow.gif)](docs/guide/assets/workflow.gif)

*Herdr Desktop demo with test data. The interface, conversation and deployment are simulated.*

## Your first task with an agent

[Set up Codex as the manager](docs/guide/installation.md) and ask it to
[create a task called `checklist`](docs/guide/first-task.md). The goal is to
draft five checks for your next release without changing any project files.

Ask “What’s in the backlog?” When you’re ready, say “Start `checklist`.”
Read the list in the task’s tab. If a check has unclear pass criteria, ask
the worker for an example.

The detailed guides are in Russian.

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

## How it works

**You** choose a task → **the manager** opens a terminal → **the worker**
saves a report → **a reviewer** checks it → **you** accept it or ask for changes.

- **Backlog.** Ask the manager to list the tasks for your project. It starts
  only the ones you choose.
- **Review.** You can have a second agent review the work. Even if the review
  passes, you decide whether to accept the result or ask for changes.
- **Code.** Each coding task gets a separate Git worktree. Check the
  [Git mode](docs/guide/workflow.md#git) before accepting the work.
  Control Workflow can merge changes into the main branch and push them
  to the remote.

An agent may send task context to its provider.
[Check permissions and data handling](docs/guide/settings.md).
Claude Code support via Herdr TUI is experimental.

[Resume a task](docs/guide/workflow.md) · [CLI reference](docs/guide/reference.md)

## Contribute

[First contribution](docs/guide/reference.md#contributing) · [Report a bug](https://github.com/Bragaman/control-workflow/issues) · [Security](docs/guide/reference.md#security)

Keep secrets and personal data out of public issues. If private vulnerability
reporting is unavailable, ask the maintainer for a private channel before
sharing details.

[Documentation](https://bragaman.github.io/control-workflow/) ·
[Source](https://github.com/Bragaman/control-workflow) · [MIT license](LICENSE)
