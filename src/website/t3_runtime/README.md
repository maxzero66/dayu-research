# Linux T3 Code 运行时适配

把投研网站（Web / A / 调度通信代理）和巡查接到 T3 Code 纳管的 Linux 运行时。dayu 的业务协议、工具、作业模型和冻结发布目录不变；这条路径不使用 macOS Seatbelt、`codex-agent-run` 和 Codex App Server，改由 systemd user 服务和 T3 Code CLI 承担进程托管、Agent 线程与 Provider/模型管理。

## 架构

```text
T3 Code（Agent 运行时）
  └─ dayu-research 项目线程 ← t3 thread start/send
         ↑                         ↑
  网站 A 的 runner shim      调度通信代理 / wake_once / 巡查提醒
  （agent_run.py）          （t3_codex_shim.py）
         ↑                         ↑
  投研网站 Web（FastAPI，systemd user）  调度状态查询（overlay/website/scheduler.py）
```

| 文件 | 作用 |
| --- | --- |
| `install.py` | Linux 安装器：生成与 macOS 版相同布局的冻结发布目录 `output/web/research/release-*`、`runtime.json`、`entry.py` 和四个 `start-*` 脚本，写 systemd user 单元，向 T3 注册项目并创建/复用调度线程，初始化网站账号 |
| `agent_run.py` | 实现 `Jobs.execute` 的 runner CLI 合约：把一次网站任务转成 `t3 thread start <项目> - --wait --json --provider ... --model ...`，回收 `turn.completed` 和最终答复，输出 schema v2 汇总（`runtime_exit_code`、`terminal`、`final_answer`、`thread_id`、`run_id`） |
| `t3_codex_shim.py` | 把旧 `codex queue --thread <id> --message <text>` 翻译为 `t3 thread send`，并把 `t3-agent.json` 中的逻辑调度 UUID 映射到实际 T3 线程 ID |
| `patrol_t3_bridge.py` | 本地 Unix WebSocket 桥，实现巡查工具用到的 Codex App Server RPC 子集（`initialize`、`thread/read`、`thread/turns/list`、`turn/start`、`turn/steer`、`thread/items/list`），转发到 `t3 thread show/send`；用 `.website-control/patrol-t3-messages.json` 保存发送原文以保证 readback 精确匹配 |
| `overlay/website/scheduler.py` | 替换原 `Scheduler.status()`：从连接 Codex WebSocket 改为调用 `t3 thread show --json` 并校验项目归属 |
| `common.py` | T3 CLI 边界：定位 `t3` 可执行文件、读写 `.website-control/t3-agent.json`、构造 `T3CODE_HOME` 环境并解析 JSON 输出 |

## 运行前提

- Linux，且可用 `systemd --user`；Python 3.11 虚拟环境 `.venv`；`websockets` 等公共依赖按 `requirements-linux.txt` 安装。
- T3 Code CLI 可用。默认从 `$T3CODE_HOME`（缺省 `/data/t3`）下的 `runtime/versions/*/t3` 或 `runtime/current/t3` 查找，也可用 `--t3-bin` 指定。
- 安装器会写入 `config/website.json`（本机配置，Git 忽略）：`execution.provider`、`execution.scheduler.thread`（逻辑 UUID）与 `execution.scheduler.remote`（指向 `.website-control/t3-agent.sock`）。实际 T3 线程 ID 和 provider 映射保存在 `.website-control/t3-agent.json`。

## 安装与运行

在项目根目录执行：

```sh
.venv/bin/python -m src.website.t3_runtime.install \
  --port 18765 --init-auth
```

- 端口按本机空闲端口指定；默认的 8765 可能与同机其他服务冲突。
- 首次安装需要 `--init-auth`，安装器会生成随机密码并写入 `.website-control/web-state/auth/INITIAL_PASSWORD.txt`（0600）；已有认证库时不会重置密码。
- 默认 provider 映射读取 `$T3CODE_HOME/userdata/settings.json` 的 `defaultModelSelection`；可用 `--provider claude --model <slug> --option effort=high` 覆盖。
- 服务管理：

```sh
systemctl --user start dayu-website.target
systemctl --user status dayu-website-web dayu-website-agent dayu-website-scheduler-bridge dayu-patrol-bridge
journalctl --user -u dayu-website-web -f
```

- 浏览器访问本机 `http://127.0.0.1:<port>`；远程使用 SSH 端口转发。

## 巡查传输配置

巡查主线程与公司执行线程直接使用 T3 线程 ID（`mcp:...`）。巡查控制记录的 `transport` 指向 T3 兼容桥和 queue shim，`src.tasks.patrol` 的命令行接口不变：

```json
"transport": {
  "kind": "codex_queue",
  "codex": "/绝对项目目录/.website-control/t3-bin/t3_codex_shim.py",
  "socket": "/绝对项目目录/.website-control/t3-patrol.sock"
}
```

- `dayu-patrol-bridge.service` 常驻监听 `.website-control/t3-patrol.sock`（0600），不依赖 Codex App Server。
- 通知：`notify` 经桥调用 `t3 thread send <目标线程> - --json`，记录返回的 T3 `runId` 作为 `turn_id`。T3 `thread send` 不能 steer 正在执行的轮次，忙线程会把消息排为下一轮；桥向巡查声明线程空闲，使通知统一走 `turn/start`。
- 回读：`readback` 经 `thread/items/list` 读取对应 `runId` 的消息。T3 CLI 会去掉消息首尾换行，桥保存发送原文以恢复精确文本匹配。
- 提醒：`reminder` 仍调用 `codex queue --thread <主线程> --message ... --resume`，由 `t3_codex_shim.py` 转成 `t3 thread send`。

## 边界与尚未适配

- 网站任务由 T3 指定 provider 执行，不再套外层 Seatbelt 沙箱；T3 线程默认沿用 `runtimeMode=full-access`。需要隔离时须在 T3 Provider/项目配置或独立系统用户层处理。
- iMessage 通知仍依赖 macOS。
- 升级 T3 Code 或 dayu 上游后需重跑安装器并重启服务；安装器依赖 T3 CLI 的 JSON 字段和 dayu 发布文件清单，任一变更需同步适配。
- 本适配不改变 dayu 的数据契约、业务协议和发布/审核边界；网页任务完成判定仍按 `src/website/jobs.py` 检查外层退出码、原生退出码、`turn.completed` 与非空答复。
