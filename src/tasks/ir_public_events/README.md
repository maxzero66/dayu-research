# 公司公开活动资料收集固定运行说明

任务入口：`config/schedule/tasks/公司公开活动资料收集.md`。这是Agent判断型任务：由 `scheduler_runner` 独立单轮直接执行（无旧调度父端 manifest/ledger），也兼容旧调度器按 manifest 派发；复用既有固定工具，不为每轮复制脚本或另建调度器。

## 执行入口与依赖

1. 读AGENTS、任务全文、本轮公司快照和 `handbook/README.md#分步执行与接续`，调用下载时完整读取 `handbook/财报下载.md`。独立运行按任务定义独立运行节从初始指令读取本轮 `run_id`、`fixed_cutoff`（检查窗口结束时刻）、调度时区与合并的到期触发时刻，不读 manifest；旧调度父端模式按[范围与输入](../../../config/schedule/tasks/公司公开活动资料收集.md#范围与输入)读取原 `task_context.fixed_cutoff`、时区及任务身份。实际工具和规则版本进入本轮依据。
2. 读[下载工程索引](../../research_tools/WORKFLOW.md#download)与[官方入口采集](../../research_tools/README.md#官方入口采集)。官方页面、公开接口和附件复用 `src.research_tools.capture` 的显式目标及下载工具；IR入口可只读借鉴新闻sources，但不得用它替代当前登记公司范围或未经核实的活动事实。
3. 查源原始响应/解析放 `orch/workpapers/<run_id>/`。需要分页或格式核验时使用公共disclosures/cninfo/文件工具；机械报告只证明声明的范围。启动浏览器前（含自动回退）遵守[本机浏览器启动与恢复](../../research_tools/BROWSER_RUNTIME.md)，不重复已知受限启动、探测或接管其他任务浏览器。
4. 原件、媒体与转录按下载协议及 `src/research_tools/AUDIO.md`；仅在实际需要时调用适用工具。先查已有同活动/同版本结果，尤其避免与已登记外部任务重复处理。
5. 独立运行时执行者在本轮调度目录 `records/scheduler/runs/<调度run_id>/` 保存选择、执行证据、覆盖与 `task.json`，不发布 ledger 回执、不调用 `codex queue`，也没有父端通知。旧调度父端模式下，子任务只在自己的 manifest 身份下保存选择、执行证据及回执；父端按[新资料通知](../../../config/schedule/tasks/公司公开活动资料收集.md#新资料imessage通知)单独保存本轮启用依据，使用既有调度账本接纳回执、核办通知并维护等待。

## 新轮公司范围

旧调度父端模式由调度父端派发前运行 `.venv/bin/python -m src.tasks.company_scope`；独立运行时由执行者在本轮开始时运行同一入口，不传 `--company`，将标准输出的原始 JSON 字节保存为 `records/scheduler/runs/<调度run_id>/company_snapshot.json` 并计算其 SHA-256。仅限部分主体时逐一追加 `--company <登记名>`，省略仅适用于获准读取全部登记的任务。按[共用设置](../../../schemas/watchlist/v0.1.0/README.md)核对身份和停用项。旧停用项在授权范围内无法解析时报告待核，不扩大读取范围。将标准输出的原始 JSON 字节作为 company_snapshot 绑定 SHA-256，旧调度父端模式沿原 manifest 交接、恢复不重取；独立运行在本轮调度目录冻结，同轮重试若 run_id 变化仍读取最新登记与停用设置。只处理 `enabled=true` 的公司，保留 identifiers 核查身份。

## 当前跟进数据

`records/disclosure/公司公开活动资料跟进.json` 是本任务唯一当前跟进入口；schema_version=1，companies按稳定登记路径关联主体、窗口、已核入口及未决范围，`events` 的键是稳定活动 ID，条目内的 `event_id` 可省略，提供时须与键相同。`company` 填登记名，`event_date_original` 填已核当地日期，阅读稿和录音分别在同一材料对象内保存 `path` 与 `sha256`。另存官方 event ID/URL、时区、发言人、材料列表、外部在途及依据。未知信息保留null；发现、取得和核验分别记实。没有旧状态不推定没有历史成果，先盘点当前实际资料。

首轮由执行者按实际公司登记建立必要条目。恢复同run读原范围快照，不覆盖原已核选择；新轮才读最新登记和停用设置。状态保存通过 `schemas.file_transactions` 的共同锁、重读合并、原子替换及读回，保留未涉及公司和原待补事项。不要另写财报披露计划的整个旧副本，不将公开活动追踪混成季度财报完成记录。

本轮最小选择记录包含：scheduler_run_id、实际Cron/manual身份、fixed_cutoff、timezone、company_snapshot及SHA、逐公司本轮窗口与选择原因、采用IR入口、复用/外部在途依据、实际跟进结果、既有材料身份/SHA比较及已核新增列表、剩余条件及使用工程版本。独立运行时 scheduler_run_id 取 runner 本轮 run_id，实际 Cron 身份取合并的到期触发时刻，fixed_cutoff 取检查窗口结束时刻，timezone 取调度时区，选择记录写入本轮调度目录 `records/scheduler/runs/<调度run_id>/`。

## 股东大会线索交接

新发现和旧待补都先执行[任务书的范围判断](../../../config/schedule/tasks/公司公开活动资料收集.md#范围与输入)。核实属年度股东大会或临时股东大会时，在原跟进文件 `events[稳定活动ID]` 标明 `meeting_kind`（`年度股东大会` 或 `临时股东大会`）和 `company`（登记名），保留官方标题、入口、时间及时区、证据、原件版本、未决事项和登记副作用。只交接线索，不为会议创建研究参考目录，不触发通知或另开调度。既有活动记录不删除。

例如 `events["ir-1"]` 的 `company` 为“示例”、`meeting_kind` 为“年度股东大会”。[股东大会入口](../financial_reports/README.md#股东大会选择)在下一正常轮读取并标出本场 `evidence_sha256`。以同主体、同一活动 ID 的已核关联及证据确认接收，之前保持待核且不自行下载。接收后不再作为公开活动待补。改期或新材料沿原 ID 更新依据，禁止双写下载状态。

用户明确指定移交已在公开活动清单收录的历史股东大会时，保留原登记和依据，交财报任务按[历史场次移交](../financial_reports/README.md#历史场次移交)处理。禁止在普通发布中删项或换 ID。

## 累计清单

核准整表读取权限后按[清单契约](../../../schemas/ir-public-events/v1.0.0/README.md)维护 `output/公司公开活动资料.json` 及其同名 Markdown。以当前 JSON 和其文件 SHA-256 为基线，按跟进记录中的活动 ID 合并已核变化，保留范围外场次、多稿、限制和旧依据。先保存跟进并释放锁，再处理清单。完整候选放在 `orch/workpapers/<run_id>/`。发布前逐场核对实际新增、时间轴配对、底本选择、来源与限制，核对摘要中的数字和范围。

在项目根目录执行。独立运行和子端仅在清单有变时使用第一条，交付方再使用第二条核验；旧调度父端模式由父子分别使用第二条核验。两条均返回文件哈希、公司数、场次数、资料数和本地链接数。

```sh
.venv/bin/python -m src.tasks.ir_public_events.catalog --publish "$candidate" --base-sha256 "$base_sha256"
.venv/bin/python -m src.tasks.ir_public_events.catalog
```

仅有历史 Markdown 时基线用其文件 SHA-256，首份 JSON 必须能逐字节复现原清单。确认从未交付过且两份均不存在时才用 `new`。版本冲突先重读并重新合并，缺失、校验失败或部分写入时暂停交付。按契约核实原候选后恢复，禁止重跑收集或通知。

## 验收与返回

按[任务书的逐场验收要求](../../../config/schedule/tasks/公司公开活动资料收集.md#交付与父子边界)核对本轮来源、身份、窗口、版本、实际覆盖和未决部分，确认可返回后再发布回执。只从已核依据形成可读结果。将永久保留的原件及支持交付的必要依据放在获准持久位置，其余候选/原始抓取/命令日志不整体搬入records。

确认可返回后，旧调度父端模式用 `ledger.py receipt` 发布原轮回执并核 `completion_wake`，交付声明与通知按任务书处理，子端禁止接触通知私密上下文和自行发送。独立运行按任务定义独立运行节把同一口径的返回内容写入本轮调度目录的 `task.json` 并在最终答复汇报，不调用 ledger 或发送通知；任务书的父子核验、清单交付和验收内容不变。
