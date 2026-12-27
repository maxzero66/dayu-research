#!/usr/bin/env python3
"""Codex App Server compatible Unix WebSocket bridge backed by T3 threads.

dayu's patrol tools speak a small subset of the Codex App Server protocol:
initialize, thread/read, thread/turns/list, turn/start, turn/steer and
thread/items/list. This bridge serves only those methods over a local Unix
socket and maps each call to ``t3 thread show/send``.

T3's ``thread send`` cannot steer an in-flight turn; a busy thread receives
the message as its next turn. The bridge therefore reports T3 threads as idle
to patrol and routes notifications through ``turn/start``; readback follows
the new T3 run returned by ``thread send --json``.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from websockets.sync.server import serve  # noqa: E402

MESSAGE_LIMIT = 500


class Bridge:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.config = common.load_config(self.root)
        if not self.config.get("project"):
            self.config["project"] = str(self.root)
        self.sent_path = self.root / ".website-control/patrol-t3-messages.json"
        self.sent_lock = threading.Lock()
        self.sent = {}
        if self.sent_path.is_file():
            try:
                data = json.loads(self.sent_path.read_text())
                if isinstance(data, dict):
                    self.sent = data
            except (OSError, json.JSONDecodeError):
                self.sent = {}

    @staticmethod
    def _key(thread_id: str, run_id: str) -> str:
        return f"{thread_id}|{run_id}"

    def remember_sent(self, thread_id: str, run_id: str, text: str) -> None:
        key = self._key(thread_id, run_id)
        with self.sent_lock:
            self.sent.setdefault(key, []).append(text)
            if len(self.sent) > 500:
                for old in list(self.sent.keys())[:100]:
                    self.sent.pop(old, None)
            tmp = self.sent_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.sent, ensure_ascii=False))
            tmp.chmod(0o600)
            tmp.replace(self.sent_path)

    def original_texts(self, thread_id: str, run_id: str) -> list[str]:
        with self.sent_lock:
            return list(self.sent.get(self._key(thread_id, run_id), []))

    def _show(self, thread_id: str, messages: int) -> dict:
        proc = common.run_t3(
            self.config,
            ["thread", "show", str(thread_id), "--json", "--messages", str(messages)],
            timeout=25,
        )
        data = common.parse_json_output(proc, "t3 thread show")
        thread = data.get("thread") or {}
        project_id = self.config.get("project_id")
        if project_id and thread.get("projectId") not in (None, project_id):
            raise ValueError("线程不属于已登记的 dayu-research T3 项目")
        return data

    def dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            return {"serverInfo": {"name": "dayu-t3-patrol-bridge", "version": "1.0"},
                    "capabilities": {"experimentalApi": True}}
        if method == "thread/read":
            thread_id = params.get("threadId")
            if not isinstance(thread_id, str) or not thread_id:
                raise ValueError("threadId is required")
            data = self._show(thread_id, 0)
            thread = data["thread"]
            return {"thread": {
                "id": thread_id,
                "cwd": str(self.root),
                "name": thread.get("title"),
                "status": {"type": "idle"},
                "t3Status": thread.get("status"),
                "latestRunId": thread.get("latestRunId"),
                "activeRunId": thread.get("activeRunId"),
            }}
        if method == "thread/turns/list":
            thread_id = params.get("threadId")
            if not isinstance(thread_id, str) or not thread_id:
                raise ValueError("threadId is required")
            data = self._show(thread_id, MESSAGE_LIMIT)
            thread = data["thread"]
            runs = []
            for message in data.get("messages") or []:
                run_id = message.get("runId")
                if run_id and run_id not in runs:
                    runs.append(run_id)
            limit = params.get("limit")
            if isinstance(limit, int) and limit > 0:
                runs = runs[-limit:]
            active = thread.get("activeRunId")
            return {"data": [{"id": run_id, "status": "inProgress" if run_id == active else "completed"}
                             for run_id in runs]}
        if method in ("turn/start", "turn/steer"):
            thread_id = params.get("threadId")
            if not isinstance(thread_id, str) or not thread_id:
                raise ValueError("threadId is required")
            texts = [entry.get("text", "") for entry in params.get("input") or []
                     if isinstance(entry, dict) and entry.get("type") == "text"]
            text = "\n".join(texts)
            if not text.strip():
                raise ValueError("turn input has no text")
            self._show(thread_id, 0)
            proc = common.run_t3(self.config, ["thread", "send", thread_id, "-", "--json"],
                                 input_text=text, timeout=25)
            result = common.parse_json_output(proc, "t3 thread send")
            run_id = result.get("runId")
            if not isinstance(run_id, str) or not run_id:
                raise ValueError("t3 thread send returned no runId")
            self.remember_sent(thread_id, run_id, text)
            if method == "turn/steer":
                return {"turnId": run_id, "threadId": thread_id, "messageId": result.get("messageId")}
            return {"turn": {"id": run_id}, "threadId": thread_id, "messageId": result.get("messageId")}
        if method == "thread/items/list":
            thread_id = params.get("threadId")
            if not isinstance(thread_id, str) or not thread_id:
                raise ValueError("threadId is required")
            turn_id = params.get("turnId")
            data = self._show(thread_id, MESSAGE_LIMIT)
            originals_by_run = {}
            for message in data.get("messages") or []:
                run_id = message.get("runId")
                if run_id and run_id not in originals_by_run:
                    originals_by_run[run_id] = iter(self.original_texts(thread_id, run_id))
            items = []
            for index, message in enumerate(data.get("messages") or []):
                run_id = message.get("runId")
                if turn_id and run_id != turn_id:
                    continue
                role = message.get("role")
                text = message.get("text", "")
                item_id = f"{thread_id}:{run_id}:msg:{index}"
                if role == "user":
                    original = next(originals_by_run.get(run_id, iter(())), None)
                    if original is not None and original.strip() == text.strip():
                        text = original
                    item = {"type": "userMessage", "id": item_id, "clientId": None,
                            "content": [{"type": "text", "text": text}]}
                elif role == "assistant":
                    item = {"type": "agentMessage", "id": item_id, "text": text}
                else:
                    continue
                items.append({"turnId": run_id, "item": item})
            if params.get("sortDirection") == "desc":
                items.reverse()
            limit = params.get("limit")
            if isinstance(limit, int) and limit > 0:
                items = items[:limit]
            return {"data": items, "nextCursor": None}
        raise ValueError(f"unsupported method: {method}")


def serve_socket(bridge: Bridge, socket_path: Path):
    if socket_path.exists():
        info = socket_path.lstat()
        import stat
        if not stat.S_ISSOCK(info.st_mode):
            raise ValueError(f"refusing to replace non-socket path: {socket_path}")
        socket_path.unlink()
    socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(socket_path))
    os.chmod(socket_path, 0o600)
    sock.listen(16)

    def handler(connection):
        for raw in connection:
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if "id" not in message:
                continue
            request_id = message["id"]
            try:
                result = bridge.dispatch(message.get("method", ""), message.get("params") or {})
                response = {"id": request_id, "result": result}
            except Exception as exc:  # noqa: BLE001 - RPC errors are data
                response = {"id": request_id, "error": {"code": -32000, "message": str(exc)}}
            connection.send(json.dumps(response, ensure_ascii=False))

    server = serve(handler, sock=sock, unix=True, max_size=None)

    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--socket", required=True)
    args = parser.parse_args(argv)
    bridge = Bridge(Path(args.root))
    serve_socket(bridge, Path(args.socket))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
