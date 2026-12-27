#!/usr/bin/env python3
"""Translate dayu's legacy ``codex queue`` calls into T3 ``thread send``.

Supported form (used by website scheduler bridge, wake_once and patrol):
  queue --thread <id> --message <text> [--remote <unix://...>] [--resume]
The thread id may be a logical dayu UUID mapped through t3-agent.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def parse_queue(argv: list[str]) -> tuple[str, str]:
    if not argv or argv[0] != "queue":
        raise ValueError("only 'queue' is supported by the T3 codex shim")
    thread = None
    message = None
    index = 1
    while index < len(argv):
        token = argv[index]
        if token in ("--thread", "--message", "--remote", "--remote-auth-token-env"):
            if index + 1 >= len(argv):
                raise ValueError(f"{token} requires a value")
            value = argv[index + 1]
            if token == "--thread":
                thread = value
            elif token == "--message":
                message = value
            index += 2
        elif token in ("--resume",):
            index += 1
        elif token.startswith("--thread="):
            thread = token.split("=", 1)[1]
            index += 1
        elif token.startswith("--message="):
            message = token.split("=", 1)[1]
            index += 1
        else:
            raise ValueError(f"unsupported argument: {token}")
    if not thread or message is None:
        raise ValueError("queue requires --thread and --message")
    return thread, message


def resolve_thread(config: dict, thread: str) -> str:
    if thread == config.get("scheduler_logical_thread"):
        mapped = config.get("scheduler_thread_id")
        if mapped:
            return str(mapped)
    mapping = config.get("thread_map") or {}
    if isinstance(mapping, dict) and thread in mapping:
        return str(mapping[thread])
    return thread


def main(argv: list[str]) -> int:
    try:
        thread, message = parse_queue(argv)
        config = common.load_config(Path.cwd())
        target = resolve_thread(config, thread)
        proc = common.run_t3(config, ["thread", "send", target, "-"], input_text=message)
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return proc.returncode
    except Exception as exc:  # noqa: BLE001
        print(f"t3_codex_shim: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
