#!/usr/bin/env python3
"""Install dayu's research website on Linux backed by T3 Code managed threads.

Unlike dayu's macOS installer, this creates the same frozen release layout and
three-role runtime (web / agent / scheduler-bridge), but replaces Seatbelt and
Codex with systemd user units and the T3 Code CLI.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import pwd
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402

DEFAULT_ROOT = Path(__file__).resolve().parents[3]
FROZEN_FILES = (
    "src/tasks/company_scope.py", "src/research_tools/artifacts.py",
    "src/research_tools/media.py", "src/research_tools/media_common.py",
    "src/web_transcript/events.py", "src/web_transcript/library.py",
    "src/web_transcript/site.py", "src/web_transcript/templates/index.html",
    "src/web_transcript/templates/report.html", "src/tasks/material_catalog.py",
    "src/tasks/ir_public_events/catalog.py", "src/tasks/financial_reports/meeting_catalog.py",
    "src/tasks/financial_reports/meetings.py", "schemas/file_transactions.py",
    "schemas/ir-public-events/v1.0.0/schema.json",
    "schemas/shareholder-meetings/v0.1.0/schema.json",
    "schemas/shareholder-meeting-catalog/v1.0.0/schema.json",
    "schemas/web-transcript/v1.0.0/site-config.schema.json",
    "schemas/web-transcript/v1.0.0/report-data.schema.json",
    "schemas/company-registry/v0.1.0/schema.json",
    "schemas/watchlist/v0.1.0/validate.py", "schemas/watchlist/v0.1.0/schema.json",
)
ENTRY = (
    "import sys\nfrom pathlib import Path\nrelease=Path(__file__).parent\n"
    "if sys.argv[1] in (\"web\",\"scheduler-bridge\"):\n"
    " sys.path.insert(0,str(release/\"web-libs\"))\n"
    "sys.path.insert(0,str(release))\nfrom website.entry import main\nmain()\n"
)


def run(cmd, **kwargs):
    return subprocess.run(cmd, text=True, capture_output=True, **kwargs)


def t3_config(t3_bin: str) -> dict:
    return {"t3_bin": t3_bin, "t3_base_dir": common.DEFAULT_T3_BASE}


def ensure_project(root: Path, config: dict) -> str | None:
    proc = common.run_t3(config, ["thread", "list", "--project", str(root), "--json"])
    if proc.returncode == 0:
        try:
            items = json.loads(proc.stdout)
        except json.JSONDecodeError:
            items = []
        if items and isinstance(items[0], dict):
            return items[0].get("projectId")
        return config.get("project_id")
    proc = common.run_t3(config, ["project", "add", str(root), "--title", "dayu-research"])
    if proc.returncode != 0:
        raise RuntimeError(f"failed to register dayu-research in T3: {proc.stderr.strip()}")
    match = re.search(r"Added project ([0-9a-fA-F-]{36})", proc.stdout)
    return match.group(1) if match else config.get("project_id")


def default_t3_model() -> tuple[str, str]:
    settings = Path(common.DEFAULT_T3_BASE) / "userdata/settings.json"
    if settings.is_file():
        data = json.loads(settings.read_text())
        selection = data.get("defaultModelSelection") or {}
        if selection.get("instanceId") and selection.get("model"):
            return str(selection["instanceId"]), str(selection["model"])
    return "claudeAgent", "claude-deepseek-v4.1-flash[1m]"


def provider_mapping(provider: str, model: str | None, options: list[str]) -> tuple[str, dict]:
    default_instance, default_model = default_t3_model()
    if provider in ("claude", "claudeAgent"):
        instance = "claudeAgent"
    else:
        instance = provider
    payload_model = model or (default_model if instance == default_instance else None)
    if not payload_model:
        raise ValueError(f"--model is required for T3 provider '{provider}'")
    parsed_options = {}
    for item in options:
        if "=" not in item:
            raise ValueError(f"--option must be key=value: {item}")
        key, value = item.split("=", 1)
        parsed_options[key] = value
    return provider, {"provider": instance, "model": payload_model, "options": parsed_options}


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def install(args) -> dict:
    root = Path(args.root).resolve(strict=True)
    if not (root / ".website-control/current").exists() and port_in_use(args.port):
        raise ValueError(f"port {args.port} is already in use on 127.0.0.1; pass --port with a free port")
    sys.path.insert(0, str(root))
    from src.research_tools.artifacts import write_bytes_new
    from src.website.auth import AuthStore, database_path, migrate_legacy
    from src.website.config import Settings
    from src.website.freeze import freeze_web_dependencies

    t3_bin = common.find_t3_bin(args.t3_bin)
    config_path = root / "config/website.json"
    control = root / ".website-control"
    if control.is_symlink():
        raise ValueError("control directory may not be a symlink")
    control.mkdir(mode=0o700, parents=True, exist_ok=True)
    control.chmod(0o700)
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_new(config_path, (root / "config/website.sample.json").read_bytes())
    raw_config = json.loads(config_path.read_text())
    logical_uuid = raw_config.get("execution", {}).get("scheduler", {}).get("thread")
    try:
        uuid.UUID(str(logical_uuid))
    except (ValueError, TypeError):
        logical_uuid = str(uuid.uuid4())
    provider_key = args.provider
    provider_key, mapping = provider_mapping(provider_key, args.model, args.option)
    raw_config.setdefault("execution", {})["provider"] = provider_key
    scheduler_cfg = raw_config["execution"].setdefault("scheduler", {})
    scheduler_cfg["thread"] = logical_uuid
    scheduler_cfg["remote"] = "unix://" + str(control / "t3-agent.sock")
    scheduler_cfg.setdefault("tasks_directory", "config/schedule/tasks")
    scheduler_cfg.setdefault("crontab", "config/schedule/crontab")
    scheduler_cfg.setdefault("state", "records/scheduler/state.json")
    scheduler_cfg.setdefault("receipts_directory", "records/website/receipts")
    config_path.write_text(json.dumps(raw_config, ensure_ascii=False, indent=2))
    settings = Settings.load(root, config_path)

    adapter_config = {
        "t3_bin": t3_bin,
        "t3_base_dir": common.DEFAULT_T3_BASE,
        "project": str(root),
        "providers": {provider_key: mapping},
        "default_provider": provider_key,
        "job_timeout_seconds": 3600,
        "scheduler_logical_thread": logical_uuid,
        "scheduler_thread_id": None,
        "project_id": None,
    }
    previous = {}
    if (root / ".website-control/t3-agent.json").is_file():
        try:
            previous = common.load_config(root)
        except Exception:
            previous = {}
    adapter_config["project_id"] = ensure_project(root, {**t3_config(t3_bin), **(previous or {})})

    releases = root / "output/web/research"
    if any(p.is_symlink() for p in (root / "output", releases.parent, releases)):
        raise ValueError("release directory and its parents may not be symlinks")
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    releases.chmod(0o700)
    auth_path = database_path(control)
    password = None
    if not auth_path.exists():
        if not args.init_auth:
            raise ValueError('auth database missing; rerun with --init-auth to generate the initial password')
        auth_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        password = secrets.token_urlsafe(12)
        AuthStore.initialize(auth_path, password)
    migrate_legacy(control)
    release = releases / ("release-" + datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8])
    release.mkdir(mode=0o700)
    shutil.copytree(root / "src/website", release / "website",
                    ignore=shutil.ignore_patterns("__pycache__", "tests", "mockups", "experiments"))
    shutil.copyfile(HERE / "overlay/website/scheduler.py", release / "website/scheduler.py")
    freeze_web_dependencies(release / "web-libs")
    for section in ("watchlist", "disclosure_plan"):
        rel = settings.data[section]["contract_directory"]
        shutil.copytree(root / rel, release / rel, ignore=shutil.ignore_patterns("__pycache__"))
    for rel in FROZEN_FILES:
        target = release / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(root / rel, target)
    (release / "config.json").write_text(json.dumps(settings.data, ensure_ascii=False, indent=2))

    for name in ("web-state", "agent-state", "patrol-state", "ipc", "scheduler-state", "scheduler-ipc", "t3-bin", "systemd"):
        (control / name).mkdir(mode=0o700, exist_ok=True)
    for role in ("ipc", "scheduler-ipc"):
        token_path = control / role / "token"
        if not token_path.exists():
            token_path.write_text(secrets.token_urlsafe(32))
            token_path.chmod(0o600)

    t3_bin_dir = control / "t3-bin"
    for name in ("common.py", "agent_run.py", "t3_codex_shim.py", "patrol_t3_bridge.py"):
        shutil.copyfile(HERE / name, t3_bin_dir / name)
        (t3_bin_dir / name).chmod(0o700 if name != "common.py" else 0o600)
    runner = t3_bin_dir / "agent_run.py"
    codex_shim = t3_bin_dir / "t3_codex_shim.py"

    if previous.get("scheduler_thread_id") and not args.new_scheduler_thread:
        adapter_config["scheduler_thread_id"] = previous["scheduler_thread_id"]
    if not adapter_config.get("scheduler_thread_id"):
        prompt = "你是 dayu-research 的调度父线程。现在只回复：调度线程已就绪。不要执行其他操作。"
        command = ["thread", "start", str(root), "-", "--title", "dayu 调度线程",
                   "--wait", "--json", "--provider", mapping["provider"]]
        if mapping.get("model"):
            command += ["--model", mapping["model"]]
        for key, value in (mapping.get("options") or {}).items():
            command += ["--option", f"{key}={value}"]
        proc = common.run_t3(adapter_config, command, input_text=prompt, timeout=300)
        data = common.parse_json_output(proc, "create scheduler thread")
        adapter_config["scheduler_thread_id"] = data.get("threadId")
        if not adapter_config["scheduler_thread_id"]:
            raise RuntimeError("T3 returned no threadId for the scheduler thread")
    common.save_config(root, adapter_config)

    runtime = {
        "root": str(root), "control": str(control), "release": str(release),
        "port": args.port, "web_python": str(Path(sys.executable).resolve()),
        "runner": str(runner), "codex": str(codex_shim),
        "agent_home": str(control / "agent-state/t3"),
    }
    (release / "runtime.json").write_text(json.dumps(runtime, indent=2))
    (release / "entry.py").write_text(ENTRY)
    (control / "current").write_text(str(release))

    roles = {
        "web": ("web-state", [runtime["web_python"], "-I", "-S", "-B"]),
        "agent": ("agent-state", [str(root / ".venv/bin/python"), "-I", "-B"]),
        "scheduler-bridge": ("scheduler-state", [runtime["web_python"], "-I", "-S", "-B"]),
    }
    for role, (home_name, python) in roles.items():
        home = control / home_name
        (home / "tmp").mkdir(exist_ok=True)
        env = {
            "HOME": str(home), "T3CODE_HOME": common.DEFAULT_T3_BASE,
            "PATH": f"{root}/.venv/bin:{t3_bin_dir}:/opt/agent-runtime/node-v22.23.4-linux-x64/bin:/usr/local/bin:/usr/bin:/bin",
            "TMPDIR": str(home / "tmp") + "/", "PYTHONDONTWRITEBYTECODE": "1",
        }
        command = [*python, str(release / "entry.py"), role, str(release / "runtime.json")]
        script = "#!/bin/sh\nset -eu\numask 077\ncd " + json.dumps(str(root)) + "\nexec env -i " + " ".join(
            f"{key}={json.dumps(value)}" for key, value in env.items()) + " " + " ".join(
            json.dumps(part) for part in command) + "\n"
        script_path = control / f"start-{role}"
        script_path.write_text(script)
        script_path.chmod(0o700)

    patrol_home = control / "patrol-state"
    (patrol_home / "tmp").mkdir(exist_ok=True)
    patrol_env = {
        "HOME": str(patrol_home), "T3CODE_HOME": common.DEFAULT_T3_BASE,
        "PATH": f"{root}/.venv/bin:{t3_bin_dir}:/opt/agent-runtime/node-v22.23.4-linux-x64/bin:/usr/local/bin:/usr/bin:/bin",
        "TMPDIR": str(patrol_home / "tmp") + "/", "PYTHONDONTWRITEBYTECODE": "1",
    }
    patrol_command = [str(root / ".venv/bin/python"), "-I", "-B", str(t3_bin_dir / "patrol_t3_bridge.py"),
                      "--root", str(root), "--socket", str(control / "t3-patrol.sock")]
    patrol_script = "#!/bin/sh\nset -eu\numask 077\ncd " + json.dumps(str(root)) + "\nexec env -i " + " ".join(
        f"{key}={json.dumps(value)}" for key, value in patrol_env.items()) + " " + " ".join(
        json.dumps(part) for part in patrol_command) + "\n"
    (control / "start-patrol-bridge").write_text(patrol_script)
    (control / "start-patrol-bridge").chmod(0o700)

    systemd_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    units_dir = Path(os.environ.get("DAYU_SYSTEMD_UNIT_DIR", str(systemd_home / ".config/systemd/user")))
    units_dir.mkdir(parents=True, exist_ok=True)
    unit_roles = (("web", "web", "dayu-website-web"), ("agent", "agent", "dayu-website-agent"),
                  ("scheduler-bridge", "scheduler-bridge", "dayu-website-scheduler-bridge"),
                  ("patrol-bridge", "patrol bridge", "dayu-patrol-bridge"))
    for role, label, unit_name in unit_roles:
        unit = (
            "[Unit]\nDescription=dayu research website %s (T3 Code runtime)\nAfter=network.target\n\n"
            "[Service]\nType=simple\nWorkingDirectory=%s\nExecStart=%s\nRestart=on-failure\nRestartSec=2\n\n"
            "[Install]\nWantedBy=dayu-website.target\n"
        ) % (label, root, control / f"start-{role}")
        (units_dir / f"{unit_name}.service").write_text(unit)
        (control / "systemd" / f"{unit_name}.service").write_text(unit)
    target = ("[Unit]\nDescription=dayu research website\n"
              "Wants=dayu-website-web.service dayu-website-agent.service dayu-website-scheduler-bridge.service dayu-patrol-bridge.service\n\n"
              "[Install]\nWantedBy=default.target\n")
    (units_dir / "dayu-website.target").write_text(target)
    (control / "systemd/dayu-website.target").write_text(target)
    daemon = run(["systemctl", "--user", "daemon-reload"])
    if daemon.returncode != 0:
        print("warning: systemctl --user daemon-reload failed: " + daemon.stderr.strip(), file=sys.stderr)

    auth_note = "already initialized"
    if password is not None:
        password_file = control / "web-state/auth/INITIAL_PASSWORD.txt"
        password_file.write_text(password + "\n")
        password_file.chmod(0o600)
        auth_note = f"initialized; password saved to {password_file}"
    return {
        "release": str(release), "runtime": runtime, "provider": mapping,
        "scheduler_logical_thread": logical_uuid,
        "scheduler_thread_id": adapter_config["scheduler_thread_id"],
        "auth": auth_note,
        "start_scripts": [str(control / f"start-{r}") for r in ("scheduler-bridge", "agent", "web", "patrol-bridge")],
        "systemd_target": "dayu-website.target",
        "patrol_transport": {
            "kind": "codex_queue", "codex": str(codex_shim),
            "socket": str(control / "t3-patrol.sock"),
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--provider", default="claude")
    parser.add_argument("--model")
    parser.add_argument("--option", action="append", default=[])
    parser.add_argument("--t3-bin")
    parser.add_argument("--new-scheduler-thread", action="store_true")
    parser.add_argument("--init-auth", action="store_true")
    args = parser.parse_args(argv)
    result = install(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
