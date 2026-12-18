#!/usr/bin/env python3
"""Собрать компактный срез последних задач с запусками для ретро панели."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import re
from pathlib import Path


STALE_CONCLUSIONS = {
    "Снимок устарел до запуска",
    "Результат изменён во время ревью; заключение устарело",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("Недопустимый ID")
    return value


def read_run(root, task, run_id):
    run = read_json(root / "runs" / identifier(run_id) / "state.json")
    if run["id"] != run_id or run["task"] != task["id"] or run_id not in task["runs"]:
        raise ValueError(f"Нарушена связь задачи и запуска: {task['id']}")
    return run


def select_tasks(root, limit):
    tasks = []
    missing_runs = []
    for path in sorted((root / "tasks").glob("*.json")):
        task = read_json(path)
        if identifier(task["id"]) != path.stem:
            raise ValueError(f"Неверный ID задачи: {path.name}")
        runs = []
        for run_id in task.get("runs", []):
            try:
                runs.append(read_run(root, task, run_id))
            except FileNotFoundError:
                missing_runs.append({"task": task["id"], "run": run_id})
        if runs:
            runs.sort(key=run_order)
            tasks.append((task, runs))
    tasks.sort(key=lambda item: (run_order(item[1][-1])[0], item[0]["id"]), reverse=True)
    return tasks[:limit], missing_runs


def load_selection(root, path):
    """Взять сохранённые ID в исходном порядке и прочитать их текущие записи."""
    entries = read_json(path)
    if isinstance(entries, dict):
        entries = entries["tasks"]
    if not isinstance(entries, list):
        raise ValueError("Ожидался список задач")
    selected = []
    for entry in entries:
        task_id = identifier(entry["id"])
        task = read_json(root / "tasks" / f"{task_id}.json")
        if task["id"] != task_id:
            raise ValueError(f"Неверный ID задачи: {task_id}")
        runs = [read_run(root, task, run["id"]) for run in entry["runs"]]
        selected.append((task, runs))
    return selected, []


def run_order(run):
    return datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")), run["id"]


def startup_code(error):
    try:
        details = json.loads(error) if isinstance(error, str) else error
        return details["error"]["code"]
    except (KeyError, TypeError, ValueError):
        return None


def review_attempt(attempt):
    feedback = None
    if attempt.get("feedback_started"):
        feedback = "user" if attempt.get("feedback_user_requested") else "auto"
    return {
        **{key: attempt.get(key) for key in (
            "id", "status", "submission", "created_at", "started_at", "finished_at",
        )},
        "feedback": feedback,
        "stale_failure": (
            attempt["status"] == "failed" and attempt.get("conclusion") in STALE_CONCLUSIONS
        ),
    }


def run_summary(root, run):
    run_id = run["id"]
    error = run.get("startup_error")
    kind = None
    if error is not None:
        # Повторяет run_context из src/core.rs. Чтение run через CLI
        # может запустить сверку launcher и сохранить новый статус.
        confirmed = (
            run.get("agent_start_completed") is True or run.get("worker_start_confirmed") is True
            or run["status"] in {"running", "blocked", "review", "done"}
        )
        kind = "historical" if confirmed else "current"
    directory = root / "runs" / run_id
    try:
        attempts = read_json(directory / "agent-review.json")["attempts"]
    except FileNotFoundError:
        attempts = []
    return {
        "id": run_id,
        "created_at": run["created_at"],
        "status": run["status"],
        "profile": run.get("profile"),
        "startup_error_kind": kind,
        "startup_error_code": startup_code(error),
        "result_revision": run.get("result_revision"),
        "result_present": (directory / "result.md").is_file(),
        "checkpoint_present": (directory / "checkpoint.md").is_file(),
        "attempts": [review_attempt(attempt) for attempt in attempts],
    }


def snapshot(root, limit=None, selection=None):
    if not all((root / key).is_dir() for key in ("tasks", "runs")):
        raise ValueError("Укажите state с каталогами tasks и runs")
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if selection is None:
        selected, missing_runs = select_tasks(root, limit)
    else:
        selected, missing_runs = load_selection(root, selection)
        limit = len(selected)
    tasks = [
        {
            **{key: task.get(key) for key in ("id", "project", "status", "agent_review_policy")},
            "runs": [run_summary(root, run) for run in runs],
        }
        for task, runs in selected
    ]
    runs = [run for task in tasks for run in task["runs"]]
    attempts = [attempt for run in runs for attempt in run["attempts"]]
    return {
        "generated_at": generated_at,
        "limit": limit,
        "task_count": len(tasks),
        "task_statuses": Counter(task["status"] for task in tasks),
        "run_count": len(runs),
        "startup_error_kinds": Counter(run["startup_error_kind"] or "none" for run in runs),
        "review_attempt_statuses": Counter(attempt["status"] for attempt in attempts),
        "review_returns": Counter(attempt["feedback"] for attempt in attempts if attempt["feedback"]),
        "stale_review_failures": sum(attempt["stale_failure"] for attempt in attempts),
        "missing_run_records": missing_runs,
        "tasks": tasks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection_options = parser.add_mutually_exclusive_group()
    selection_options.add_argument(
        "--limit", type=int, default=15, help="число задач с запусками (по умолчанию 15)",
    )
    selection_options.add_argument(
        "--selection", type=Path, help="зафиксированные ID задач и запусков из selection.json",
    )
    parser.add_argument(
        "--state-root", type=Path, required=True,
        help="каталог панели с tasks и runs",
    )
    parser.add_argument(
        "--save-selection", type=Path, help="сохранить ID для повторной сверки в новый файл",
    )
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit должен быть положительным")
    try:
        data = snapshot(args.state_root.resolve(), args.limit, args.selection)
        if args.save_selection:
            ids = [
                {"id": task["id"], "runs": [{"id": run["id"]} for run in task["runs"]]}
                for task in data["tasks"]
            ]
            with args.save_selection.open("x", encoding="utf-8") as output:
                json.dump(ids, output, ensure_ascii=False, indent=2)
                output.write("\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.exit(1, f"Не удалось собрать срез: {error}\n")
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
