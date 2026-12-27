#!/usr/bin/env python3
"""dayu website A runner backed by a T3 Code managed thread.

Implements the CLI contract dayu's ``Jobs.execute`` expects:
``--provider --cwd --no-persist --full-access --prompt-file --output --stderr``.
One call starts one T3 thread in the configured project and waits for its turn.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def extract_title(prompt: str) -> str:
    marker = "用户任务："
    tail = prompt.split(marker, 1)[1] if marker in prompt else prompt
    for line in tail.splitlines():
        if line.strip():
            return "dayu: " + line.strip()[:60]
    return "dayu: 研究任务"


def write_text(path: str | None, text: str) -> None:
    if path:
        Path(path).write_text(text)


def emit_summary(summary: dict) -> None:
    print(json.dumps(summary, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument("--full-access", action="store_true")
    parser.add_argument("--prompt-file", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stderr", required=True)
    args = parser.parse_args(argv)

    cwd = Path(args.cwd).resolve()
    raw_output = ""
    stderr_text = ""
    thread_id = None
    run_id = None
    try:
        config = common.load_config(cwd)
        providers = config.get("providers") or {}
        selected = providers.get(args.provider) or providers.get(config.get("default_provider"))
        if not isinstance(selected, dict) or not selected.get("provider"):
            raise ValueError(f"no T3 provider mapping for website provider '{args.provider}'")
        prompt = Path(args.prompt_file).read_text()
        command = [
            "thread", "start", str(config.get("project", cwd)), "-",
            "--title", extract_title(prompt), "--wait", "--json",
            "--provider", str(selected["provider"]),
        ]
        if selected.get("model"):
            command += ["--model", str(selected["model"])]
        for key, value in (selected.get("options") or {}).items():
            command += ["--option", f"{key}={value}"]
        timeout = float(config.get("job_timeout_seconds", 3600))
        proc = common.run_t3(config, command, input_text=prompt, timeout=timeout)
        raw_output = proc.stdout
        stderr_text = proc.stderr
        write_text(args.output, raw_output)
        write_text(args.stderr, stderr_text)
        data = common.parse_json_output(proc, "t3 thread start")
        thread_id = data.get("threadId")
        run_id = data.get("runId")
        status = data.get("status")
        reply = data.get("reply") or ""
        terminal = "turn.completed" if status == "completed" else str(status or "failed")
        exit_code = 0 if status == "completed" else (proc.returncode or 1)
        summary = {
            "schema_version": 2,
            "source": "subagent_report",
            "runtime_exit_code": exit_code,
            "terminal": terminal,
            "final_answer": reply,
            "thread_id": thread_id,
            "run_id": run_id,
        }
        emit_summary(summary)
        return 0 if exit_code == 0 else exit_code
    except subprocess.TimeoutExpired as exc:
        stderr_text = str(exc)
        write_text(args.stderr, stderr_text)
        emit_summary({
            "schema_version": 2, "source": "subagent_report",
            "runtime_exit_code": 124, "terminal": "timeout",
            "final_answer": "", "thread_id": thread_id, "run_id": run_id,
        })
        return 124
    except Exception as exc:  # noqa: BLE001 - runner must always emit a parseable summary
        stderr_text = f"{type(exc).__name__}: {exc}"
        write_text(args.stderr, stderr_text)
        emit_summary({
            "schema_version": 2, "source": "subagent_report",
            "runtime_exit_code": 1, "terminal": "failed",
            "final_answer": "", "thread_id": thread_id, "run_id": run_id,
        })
        print(stderr_text, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
