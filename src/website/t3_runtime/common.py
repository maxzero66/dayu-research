"""Shared T3 Code CLI boundary for dayu-research adapters."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

DEFAULT_T3_BASE = os.environ.get("T3CODE_HOME") or "/data/t3"
CONFIG_REL = Path(".website-control/t3-agent.json")


def find_t3_bin(configured: str | None = None) -> str:
    if configured:
        path = Path(configured)
        if path.is_file():
            return str(path)
        raise FileNotFoundError(f"T3 binary not found: {configured}")
    candidates = []
    versions = Path(DEFAULT_T3_BASE) / "runtime/versions"
    if versions.is_dir():
        for child in sorted(versions.iterdir(), reverse=True):
            candidates.append(child / "t3")
    candidates.append(Path(DEFAULT_T3_BASE) / "runtime/current/t3")
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    found = shutil.which("t3")
    if found:
        return found
    raise FileNotFoundError("T3 binary not found under /data/t3/runtime and PATH")


def load_config(root: str | Path) -> dict:
    path = Path(root) / CONFIG_REL
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("t3-agent.json must be an object")
    return data


def save_config(root: str | Path, data: dict) -> None:
    path = Path(root) / CONFIG_REL
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    path.chmod(0o600)


def t3_env(base_dir: str | None = None, base: dict | None = None) -> dict:
    env = dict(os.environ if base is None else base)
    env["T3CODE_HOME"] = base_dir or DEFAULT_T3_BASE
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_t3(config: dict, args: list[str], *, input_text: str | None = None,
           timeout: float | None = None) -> subprocess.CompletedProcess:
    t3_bin = find_t3_bin(config.get("t3_bin"))
    return subprocess.run(
        [t3_bin, *args],
        input=input_text,
        text=True,
        capture_output=True,
        env=t3_env(config.get("t3_base_dir")),
        timeout=timeout,
    )


def parse_json_output(proc: subprocess.CompletedProcess, what: str) -> dict:
    if proc.returncode != 0:
        raise RuntimeError(
            f"{what} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:800]}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{what} returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"{what} returned non-object JSON")
    return data
