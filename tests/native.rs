use control_workflow::{args, config::Context, review, store};
use serde_json::{Value, json};
use std::{path::Path, process::Command};

#[test]
fn control_skill_command_examples_parse() {
    let commands: &[&[&str]] = &[
        &["tasks"],
        &["tasks", "--project", "lab"],
        &["tasks", "--status", "blocked"],
        &["tasks", "--status", "review"],
        &["tasks", "--all"],
        &["projects"],
        &[
            "project-create",
            "lab",
            "--name",
            "Lab",
            "--description",
            "Description",
        ],
        &[
            "project-set",
            "lab",
            "--description",
            "Description",
            "--repo",
            "/repo",
        ],
        &[
            "task-create",
            "task",
            "--project",
            "lab",
            "--title",
            "Title",
            "--goal",
            "Goal",
            "--acceptance",
            "Checks",
            "--code",
            "--task-kind",
            "implementation",
            "--complexity",
            "normal",
            "--profile",
            "terra-high",
            "--agent-review-policy",
            "auto",
            "--compact",
        ],
        &[
            "task-set",
            "task",
            "--goal",
            "Goal",
            "--acceptance",
            "Checks",
            "--status",
            "ready",
            "--compact",
        ],
        &["open", "task1", "task2"],
        &["open", "task", "--profile", "terra-high"],
        &["run", "run-id", "--compact"],
        &["show", "tasks", "task"],
        &["show", "projects", "lab"],
        &["tasks", "--project", "lab", "--all"],
        &[
            "memory-list",
            "--project",
            "lab",
            "--query",
            "topic",
            "--limit",
            "10",
        ],
        &[
            "memory-add",
            "--project",
            "lab",
            "--kind",
            "knowledge",
            "--title",
            "Fact",
            "--file",
            "/tmp/fact.md",
        ],
        &["progress", "--run", "run-id", "--text", "Done"],
        &["complete", "task"],
        &[
            "complete",
            "task",
            "--status",
            "cancelled",
            "--note",
            "Reason",
        ],
        &["git-publish", "task", "--commit-message", "Update content"],
    ];
    for command in commands {
        let argv = std::iter::once("control-workflow").chain(command.iter().copied());
        let matches = args::cli()
            .try_get_matches_from(argv)
            .unwrap_or_else(|e| panic!("{command:?}: {e}"));
        args::values(&matches).unwrap_or_else(|e| panic!("{command:?}: {e}"));
    }
    assert!(
        args::cli()
            .try_get_matches_from(["control-workflow", "task-create", "task"])
            .is_err()
    );
    assert!(
        args::cli()
            .try_get_matches_from(["control-workflow", "tasks", "--status", "unknown"])
            .is_err()
    );
}
fn context(dir: &Path) -> Context {
    std::fs::write(dir.join("config.json"), "{}").unwrap();
    let m = args::cli()
        .try_get_matches_from([
            "control-workflow",
            "--state-root",
            dir.join("state").to_str().unwrap(),
            "--bindings-root",
            dir.join("bindings").to_str().unwrap(),
            "--config",
            dir.join("config.json").to_str().unwrap(),
            "environment",
        ])
        .unwrap();
    Context::load(&m).unwrap()
}

fn assert_lease_released(worker: &Value) {
    use control_workflow::external::{self, ProcessState};
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    loop {
        let state = external::launcher_state(worker);
        if state == ProcessState::Absent {
            return;
        }
        assert_eq!(state, ProcessState::Alive);
        assert!(
            std::time::Instant::now() < deadline,
            "lease was not released"
        );
        // Parallel tests can fork with our CLOEXEC descriptor still inherited
        // until their child execs. This conservative Alive is correct.
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
}

#[test]
fn portable_policy_validation_precedence_and_legacy_compatibility() {
    use control_workflow::{core, policy};
    let temp = tempfile::tempdir().unwrap();
    let mut c = context(temp.path());
    let task = json!({"task_kind":"research","complexity":"complex"});
    let legacy = core::profile(&c, &task).unwrap();
    assert_eq!(legacy["model"], "default");
    assert_eq!(legacy["model_selection"]["source"], "legacy");
    let local = json!({"model_policy":"builtin","model_overrides":{"profiles":{"luna":{"reasoning_effort":"high"}}}});
    policy::load(&mut c.settings, None, &local).unwrap();
    let auto = core::profile(&c, &task).unwrap();
    assert_eq!(auto["profile"], "sol-high");
    let mut selected = task.clone();
    selected["profile"] = json!("terra");
    assert_eq!(
        core::profile(&c, &selected).unwrap()["model"],
        "gpt-6.1-terra"
    );
    let run = core::profile_for_run(&c, &selected, Some("luna")).unwrap();
    assert_eq!(run["model"], "gpt-6-luna");
    assert_eq!(run["reasoning_effort"], "high");
    assert_eq!(run["model_selection"]["source"], "run");
    assert!(policy::check_reuse(Some(&run), &auto).is_err());
    assert!(policy::check_reuse(Some(&run), &run).is_ok());
    assert!(core::profile_for_run(&c, &task, Some("missing")).is_err());
    for bad in [
        json!({"model_policy":null}),
        json!({"model_policy":"builtin","profiles":{}}),
        json!({"model_overrides":{}}),
        json!({"model_policy":"builtin","model_overrides":{"cwd":"/host"}}),
        json!({"model_policy":"builtin","model_overrides":{"profiles":{"luna":{"reasoning_effort":"typo"}}}}),
        json!({"model_policy":"builtin","model_overrides":{"profiles":{"luna":{"model":"default"}}}}),
        json!({"model_policy":"builtin","model_overrides":{"profiles":{"luna":{"model":"/bad model"}}}}),
        json!({"model_policy":"builtin","model_overrides":{"rules":{"research":{"normal":"typo"}}}}),
        json!({"model_policy":"builtin","model_overrides":{"profiles":null}}),
        json!({"model_policy":"builtin","allowed_models":"sol"}),
    ] {
        assert!(
            policy::load(&mut c.settings.clone(), None, &bad).is_err(),
            "accepted {bad}"
        );
    }
    c.settings["allowed_models"] = json!(["gpt-6-luna"]);
    assert!(core::profile(&c, &task).is_err());
    assert!(core::profile_for_run(&c, &task, Some("luna")).is_ok());
}
#[test]
fn preserve_unknown_fields_and_split_bindings() {
    let temp = tempfile::tempdir().unwrap();
    let c = context(temp.path());
    let f = c.path("projects", "demo").unwrap();
    store::save_raw(&f,&json!({"id":"demo","name":"Demo","unknown":{"值":[1,true]},"workspace":"w1","repositories":[]})).unwrap();
    store::save_raw(
        &c.bindings.join("projects/demo.json"),
        &json!({"future_binding":{"key":42}}),
    )
    .unwrap();
    let mut v = c.read(&f).unwrap();
    v["description"] = json!("edited");
    c.save(&f, &v).unwrap();
    let round = c.read(&f).unwrap();
    assert_eq!(round["unknown"], json!({"值":[1,true]}));
    assert_eq!(round["future_binding"], json!({"key":42}));
    assert!(store::raw(&f).unwrap().get("workspace").is_none());
}
#[test]
fn identifier_traversal_and_empty_are_rejected() {
    for key in ["../escape", "", "UPPER", "-leading", "a/b"] {
        assert!(store::ident(key).is_err());
    }
}
#[test]
fn python_canonical_separators_and_unicode() {
    let v = json!({"z": [true, null, 2], "a": "Русский\n\"\\\t"});
    assert_eq!(
        String::from_utf8(review::canonical(&v)).unwrap(),
        "{\"a\": \"Русский\\n\\\"\\\\\\t\", \"z\": [true, null, 2]}"
    );
}
#[test]
fn native_package_is_independent_and_rejects_foreign_files() {
    let temp = tempfile::tempdir().unwrap();
    let c = context(temp.path());
    let exe = env!("CARGO_BIN_EXE_control-workflow");
    let real = temp.path().join("real");
    std::fs::create_dir(&real).unwrap();
    let alias = temp.path().join("alias");
    std::os::unix::fs::symlink(&real, &alias).unwrap();
    let prefix = alias.join("standalone");
    let result = Command::new(exe)
        .args([
            "--state-root",
            c.root.to_str().unwrap(),
            "--bindings-root",
            c.bindings.to_str().unwrap(),
            "--config",
            c.config.as_ref().unwrap().to_str().unwrap(),
            "package",
            "--prefix",
            prefix.to_str().unwrap(),
        ])
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stdout)
    );
    let installed = prefix.join("bin/control-workflow");
    let result = Command::new(&installed)
        .arg("--state-root")
        .arg(&c.root)
        .arg("--bindings-root")
        .arg(&c.bindings)
        .arg("--config")
        .arg(c.config.as_ref().unwrap())
        .arg("environment")
        .env("PATH", "/nonexistent")
        .output()
        .unwrap();
    assert!(result.status.success());
    let env: Value = serde_json::from_slice(&result.stdout).unwrap();
    assert_eq!(
        env["program_root"],
        json!(real.canonicalize().unwrap().join("standalone"))
    );
    assert_eq!(
        std::fs::read_dir(prefix.join("scripts")).unwrap().count(),
        1
    );
    for name in [
        "scripts/agent-retro.py",
        "README.md",
        "AGENTS.md",
        "docs/install.md",
        "docs/control-entry.md",
        "examples/config-codex.json",
        "examples/task.md",
        "skills/control-sync/SKILL.md",
        "skills/control-update/SKILL.md",
    ] {
        assert_eq!(
            std::fs::read(prefix.join(name)).unwrap(),
            std::fs::read(Path::new(env!("CARGO_MANIFEST_DIR")).join(name)).unwrap(),
            "shipped resource differs: {name}"
        );
    }
    std::fs::write(prefix.join("personal.txt"), "keep").unwrap();
    let result = Command::new(exe)
        .arg("--state-root")
        .arg(&c.root)
        .arg("--bindings-root")
        .arg(&c.bindings)
        .arg("install")
        .arg("--prefix")
        .arg(&prefix)
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert_eq!(
        std::fs::read_to_string(prefix.join("personal.txt")).unwrap(),
        "keep"
    );
}

#[test]
fn canonical_numbers_match_python_and_large_integers_survive() {
    let v: Value = serde_json::from_str(
        r#"[1e-6, 1e-5, 1e-4, 1e15, 1e16, 1.20000, -0.0, 123456789012345678901234567890]"#,
    )
    .unwrap();
    assert_eq!(
        String::from_utf8(review::canonical(&v)).unwrap(),
        "[1e-06, 1e-05, 0.0001, 1000000000000000.0, 1e+16, 1.2, -0.0, 123456789012345678901234567890]"
    );
}

#[test]
fn unicode_casefold_matches_search_contract() {
    assert_eq!(
        control_workflow::casefold::fold("Straße Σς ﬀ"),
        "strasse σσ ff"
    );
}

#[test]
fn paths_resolve_parent_components_and_broken_symlinks() {
    let temp = tempfile::tempdir().unwrap();
    let base = temp.path().canonicalize().unwrap();
    let alias = temp.path().join("alias");
    std::os::unix::fs::symlink(&base, &alias).unwrap();
    let input = alias.join("missing/../state");
    assert_eq!(
        control_workflow::config::location(&input).unwrap(),
        base.join("state")
    );
    std::os::unix::fs::symlink("absent-target", temp.path().join("link")).unwrap();
    assert_eq!(
        control_workflow::config::location(alias.join("link")).unwrap(),
        base.join("absent-target")
    );
}

#[test]
fn empty_herdr_ack_is_scoped_to_commands_without_result() {
    let temp = tempfile::tempdir().unwrap();
    let mut c = context(temp.path());
    let fake = temp.path().join("herdr");
    std::fs::write(&fake, "#!/bin/sh\nexit 0\n").unwrap();
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(&fake, std::fs::Permissions::from_mode(0o755)).unwrap();
    c.machine["herdr_executable"] = json!(fake);
    c.session = Some("isolated".into());
    assert!(c.herdr(&["pane", "rename", "w1:p1", "label"], None).is_ok());
    for args in [
        &["workspace", "create"][..],
        &["agent", "start"][..],
        &["pane", "current"][..],
    ] {
        assert!(c.herdr(args, None).is_err());
    }
}

#[test]
fn installation_update_preserves_state_and_skill_conflicts() {
    let temp = tempfile::tempdir().unwrap();
    let c = context(temp.path());
    let exe = env!("CARGO_BIN_EXE_control-workflow");
    let prefix = temp.path().join("program");
    let invoke = |binary: &Path, args: &[&str]| {
        Command::new(binary)
            .env("HOME", temp.path())
            .arg("--state-root")
            .arg(&c.root)
            .arg("--bindings-root")
            .arg(&c.bindings)
            .arg("--config")
            .arg(c.config.as_ref().unwrap())
            .args(args)
            .output()
            .unwrap()
    };
    assert!(
        invoke(
            Path::new(exe),
            &["install", "--prefix", prefix.to_str().unwrap()]
        )
        .status
        .success()
    );
    std::fs::create_dir_all(&c.root).unwrap();
    std::fs::write(c.root.join("checkpoint.md"), "saved").unwrap();
    let updated = invoke(
        Path::new(exe),
        &["install", "--prefix", prefix.to_str().unwrap()],
    );
    assert!(
        updated.status.success(),
        "stdout: {}; stderr: {}",
        String::from_utf8_lossy(&updated.stdout),
        String::from_utf8_lossy(&updated.stderr)
    );
    let output: Value = serde_json::from_slice(&updated.stdout).unwrap();
    assert!(output.get("backup").is_none());
    assert!(temp.path().join(".local/bin/control-workflow").is_symlink());
    assert_eq!(
        std::fs::read_to_string(c.root.join("checkpoint.md")).unwrap(),
        "saved"
    );
    let installed = prefix.join("bin/control-workflow");
    let dest = temp.path().join("skills");
    let args = ["skills", "--destination", dest.to_str().unwrap()];
    assert!(invoke(&installed, &args).status.success());
    assert_eq!(std::fs::read_dir(&dest).unwrap().count(), 10);
    assert!(
        invoke(
            &installed,
            &[
                "skills",
                "--destination",
                dest.to_str().unwrap(),
                "--action",
                "check"
            ]
        )
        .status
        .success()
    );
    let link = dest.join("control-task");
    std::fs::remove_file(&link).unwrap();
    std::os::unix::fs::symlink(temp.path().join("foreign"), &link).unwrap();
    assert!(
        !invoke(
            &installed,
            &[
                "skills",
                "--destination",
                dest.to_str().unwrap(),
                "--action",
                "remove"
            ]
        )
        .status
        .success()
    );
    assert_eq!(std::fs::read_dir(&dest).unwrap().count(), 10);
    let alias = temp.path().join("alias");
    std::os::unix::fs::symlink(&prefix, &alias).unwrap();
    assert!(
        !invoke(
            Path::new(exe),
            &["install", "--prefix", alias.to_str().unwrap()]
        )
        .status
        .success()
    );
}

#[test]
fn canonical_halfway_floats_match_python_rounding() {
    let v: Value =
        serde_json::from_str("[1461205785224690.2, -1250201187231379.2, 11949781134863.562]")
            .unwrap();
    assert_eq!(
        String::from_utf8(review::canonical(&v)).unwrap(),
        "[1461205785224690.2, -1250201187231379.2, 11949781134863.562]"
    );
}

#[test]
fn relocated_colon_paths_keep_targets_and_external_urls() {
    let temp = tempfile::tempdir().unwrap();
    let source = temp.path().join("reports/report.md");
    let destination = temp.path().join("memory/lab/result.md");
    let text = "[data](attachments/result:2026.txt?download=1#part)\n[web](https://example.test/a:b) [mail](mailto:person@example.test) [anchor](#part)\n`[code](attachments/result:2026.txt)`\n";
    let relocated = control_workflow::core::relocate(text, &source, &destination).unwrap();
    assert_eq!(
        relocated,
        "[data](../../reports/attachments/result%3A2026.txt?download=1#part)\n[web](https://example.test/a:b) [mail](mailto:person@example.test) [anchor](#part)\n`[code](attachments/result:2026.txt)`\n"
    );
}

#[test]
fn canonical_integer_zero_is_distinct_from_float_signed_zero() {
    let value: Value = serde_json::from_str(r#"[-0, 0, -0.0, -0e+0, 0.0, "-0"]"#).unwrap();
    assert_eq!(
        String::from_utf8(review::canonical(&value)).unwrap(),
        r#"[0, 0, -0.0, -0.0, 0.0, "-0"]"#
    );
}

#[test]
fn python_nonfinite_file_json_preserves_canonical_and_strings() {
    let temp = tempfile::tempdir().unwrap();
    let file = temp.path().join("python.json");
    let input = r#"{"values":[Infinity,-Infinity,NaN,1e309,-1e309,-0,-0.0],"text":"NaN Infinity -Infinity \\\"", "0.1234567890123456789":"untouched"}"#;
    std::fs::write(&file, input).unwrap();
    let value = store::raw(&file).unwrap();
    assert_eq!(
        String::from_utf8(review::canonical(&value)).unwrap(),
        r#"{"0.1234567890123456789": "untouched", "text": "NaN Infinity -Infinity \\\"", "values": [Infinity, -Infinity, NaN, Infinity, -Infinity, 0, -0.0]}"#
    );
    store::save_raw(&file, &value).unwrap();
    let roundtrip = store::raw(&file).unwrap();
    assert_eq!(review::canonical(&roundtrip), review::canonical(&value));
    for bad in [
        "-NaN",
        "+Infinity",
        "--Infinity",
        "Infinityx",
        "[NaN,]",
        "{Infinity:0}",
        "NaN 0",
        "[inf]",
        "[nan]",
    ] {
        std::fs::write(&file, bad).unwrap();
        assert!(store::raw(&file).is_err(), "accepted {bad}");
    }
}

#[test]
fn read_outputs_keep_nonfinite_unknown_fields() {
    let temp = tempfile::tempdir().unwrap();
    let c = context(temp.path());
    let memory = c.root.join("memory/demo/mem-demo.json");
    store::atomic(&memory, br#"{"id":"mem-demo","project":"demo","title":"Note","kind":"work","origin":"finish","run":"one","file":"memory/demo/mem-demo.md","future":NaN}"#).unwrap();
    std::fs::write(memory.with_extension("md"), "body").unwrap();
    for parameters in [
        json!({"project":"demo"}),
        json!({"project":"demo","limit":10}),
        json!({"project":"demo","limit":10,"all_versions":true}),
        json!({"project":"demo","limit":10,"submissions":"one"}),
    ] {
        let parameters = args::defaults("memory-list", parameters).unwrap();
        let value = control_workflow::core::execute(&c, "memory-list", &parameters).unwrap();
        let item = if value.is_array() {
            &value[0]
        } else {
            &value["items"][0]
        };
        assert_eq!(item["future"].to_string(), "NaN");
    }
    store::atomic(
        &c.path("notifications", "notice-demo").unwrap(),
        br#"{"title":"Notice","future":Infinity,"acknowledged":false}"#,
    )
    .unwrap();
    let value = control_workflow::core::execute(
        &c,
        "notifications",
        &args::defaults("notifications", json!({})).unwrap(),
    )
    .unwrap();
    assert_eq!(value[0]["future"].to_string(), "Infinity");
}

#[test]
fn native_process_identity_detects_previous_boot_and_pid_reuse() {
    use control_workflow::external;
    let pid = std::process::id() as i64;
    let identity = external::identity(pid).expect("current process identity");
    assert!(external::process_running(pid));
    let mut worker = json!({"worker_pid":pid,"worker_identity":identity});
    assert!(external::launcher_may_be_alive(&worker));
    let mut legacy_identity = worker["worker_identity"].clone();
    legacy_identity
        .as_object_mut()
        .unwrap()
        .remove("pid_namespace");
    assert!(external::identity_matches(pid, &legacy_identity));
    assert!(external::request_alive(
        &json!({"pid":pid,"identity":legacy_identity})
    ));
    worker["worker_identity"]["boot_id"] = json!("previous-boot");
    assert!(!external::launcher_may_be_alive(&worker));
    worker["worker_identity"] = external::identity(pid).unwrap();
    #[cfg(target_os = "linux")]
    {
        worker["worker_identity"]["start_ticks"] = json!("previous-process");
    }
    #[cfg(target_os = "macos")]
    {
        worker["worker_identity"]["start_usec"] =
            json!(worker["worker_identity"]["start_usec"].as_u64().unwrap() + 1);
    }
    assert!(!external::launcher_may_be_alive(&worker));
    assert!(!external::request_alive(
        &json!({"pid":pid,"identity":null})
    ));
}

#[test]
fn launcher_without_saved_identity_is_unknown() {
    use control_workflow::external::{self, ProcessState};
    let pid = std::process::id() as i64;
    for worker in [
        json!({"worker_pid":pid}),
        json!({"worker_pid":pid,"worker_identity":null}),
    ] {
        assert_eq!(external::launcher_state(&worker), ProcessState::Unknown);
        assert!(external::launcher_may_be_alive(&worker));
    }
}

#[test]
fn launcher_lease_is_authoritative_and_missing_evidence_is_unknown() {
    use control_workflow::external::{self, ProcessState::*};
    use std::os::fd::AsRawFd;
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("launcher.lock");
    let lease = std::fs::File::create(&path).unwrap();
    assert_eq!(
        unsafe { libc::flock(lease.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) },
        0
    );
    let r = json!({"worker_pid":2147483647,"launcher_lease":path});
    assert_eq!(external::launcher_state(&r), Alive);
    drop(lease);
    assert_lease_released(&r);
    std::fs::remove_file(&path).unwrap();
    assert_eq!(external::launcher_state(&r), Unknown);
    assert!(
        external::launcher_may_be_alive(&r),
        "unknown must block recovery"
    );
    #[cfg(target_os = "linux")]
    {
        let legacy = json!({"worker_pid":2147483647,"worker_identity":{"boot_id":external::identity(std::process::id() as i64).unwrap()["boot_id"],"start_ticks":"1"}});
        assert_eq!(external::launcher_state(&legacy), Unknown);
    }
}

#[test]
fn failed_launcher_spawn_releases_lease() {
    use control_workflow::external;
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("launcher.lock");
    let result = external::detach_launcher(
        &mut Command::new(temp.path().join("missing-executable")),
        &temp.path().join("launcher.log"),
        &path,
    );
    assert!(result.is_err());
    assert_lease_released(&json!({"launcher_lease":path}));
}

#[test]
fn signaled_command_does_not_confirm_mutation_completion() {
    let result = control_workflow::external::output(
        Command::new("/bin/sh").args(["-c", "kill -TERM $$"]),
        std::time::Duration::from_secs(2),
    );
    assert!(result.unwrap_err().to_string().contains("сигналом"));
}

#[test]
fn completed_main_publication_requires_confirmed_ancestry() {
    use control_workflow::git::{git, publication_current};
    let tmp = tempfile::tempdir().unwrap();
    let repo = tmp.path().join("repo");
    let remote = tmp.path().join("remote");
    let wt = tmp.path().join("task");
    std::fs::create_dir(&repo).unwrap();
    std::fs::create_dir(&remote).unwrap();
    let g = |args: &[&str]| git(&repo, args, false).unwrap();
    g(&["init", "-b", "main"]);
    g(&["config", "user.name", "Test"]);
    g(&["config", "user.email", "test@example.com"]);
    g(&["commit", "--allow-empty", "-m", "Initial"]);
    let initial = g(&["rev-parse", "HEAD"]);
    git(&remote, &["init", "--bare", "-b", "main"], false).unwrap();
    g(&["remote", "add", "origin", remote.to_str().unwrap()]);
    g(&["worktree", "add", "-b", "task", wt.to_str().unwrap()]);
    git(&wt, &["commit", "--allow-empty", "-m", "Task"], false).unwrap();
    let commit = git(&wt, &["rev-parse", "HEAD"], false).unwrap();
    g(&["merge", "--ff-only", "task"]);
    g(&["push", "origin", "main"]);
    let mut run = json!({"git_completion":{"status":"completed","repositories":[{
        "repository":repo,"path":wt,"branch":"task","main_branch":"main",
        "mode":"merge_main","origin":true,"origin_url_hash":review::digest(remote.to_str().unwrap().as_bytes()),
        "commit":commit,"main_commit":commit,"remote_commit":commit,"published":true
    }]}});
    assert!(publication_current(&run).unwrap());
    g(&["commit", "--allow-empty", "-m", "Later"]);
    assert!(publication_current(&run).unwrap()); // Local branch can advance alone.
    g(&["push", "origin", "main"]);
    assert!(publication_current(&run).unwrap());
    let confirmed = run.clone();
    for (field, value) in [
        ("published", json!(false)),
        ("mode", json!("push_branch")),
        ("origin", json!(false)),
        ("remote_commit", json!(initial)),
    ] {
        run["git_completion"]["repositories"][0][field] = value;
        assert!(!publication_current(&run).unwrap());
        run = confirmed.clone();
    }
    run["git_completion"]["status"] = json!("failed");
    assert!(!publication_current(&run).unwrap());
    run = confirmed.clone();
    g(&["push", "--force", "origin", &format!("{initial}:main")]);
    assert!(!publication_current(&run).unwrap());
    g(&["push", "origin", "main"]);
    g(&["update-ref", "refs/heads/main", &initial]);
    assert!(!publication_current(&run).unwrap());
    g(&["update-ref", "refs/heads/main", &commit]);
    git(&wt, &["commit", "--allow-empty", "-m", "Unreviewed"], false).unwrap();
    assert!(!publication_current(&run).unwrap());
}
