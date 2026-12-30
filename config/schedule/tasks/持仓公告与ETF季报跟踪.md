# 持仓官方公告与 ETF 季报跟踪

遵循项目根目录的 [AGENTS.md](../../../AGENTS.md)。以项目根目录解析本文件中的项目相对路径。每次调用只执行一轮官方公告与基金季报核查，再返回；不修改 `records/disclosure/财报披露计划.json`，不执行[调度协议](../../../handbook/schedudle.md)的常驻账本。

优先使用公开接口或 HTTP。确需浏览器时，先按[本机浏览器启动与恢复](../../../src/research_tools/BROWSER_RUNTIME.md)核对并在获准环境通过固定入口启动，禁止直接启动 Chrome。

## 独立运行（scheduler_runner）

本任务由 `scheduler_runner` 独立执行一轮，不设旧调度协议的父端、manifest 或 ledger 账本。初始指令给出项目根目录、任务定义、本轮 `run_id`、调度时区、检查窗口和合并的到期触发时刻时，按本节固定本轮身份：

- 调度身份：调度 run_id 取初始指令的本轮 `run_id`；固定截止 `fixed_cutoff` 与实际核查时刻均取检查窗口结束时刻（本轮实际开始时刻）；调度时区取指令给出的时区；Cron 触发身份取合并的到期触发时刻列表。同一轮内不变。直接手动执行时读取当前时间及 `config/schedule/crontab` 时区，按用户请求固定截止。
- 历史水位：列出 `records/reviews/announcement-track-*/state.json`，取最近一次包含完整 `watermarks` 的成功状态作为上次水位；无历史水位时本轮回看最近 3 天。逐公司/ETF 窗口取其 `checked_until`，缺失时取顶层水位；单次最大回看 7 天。
- 本轮记录：按 `fixed_cutoff` 在调度时区的日期 `YYYYMMDD` 创建或更新 `records/reviews/announcement-track-YYYYMMDD/`，同一天重跑先用 `.task.lock` 锁串行更新自己的文件；`task.json` 记录 `scheduler_run_id`、`fixed_cutoff`、`covered_triggers`、核查接口、新发现公告、下载路径与哈希、未下载原因、失败与阻塞项；`state.json` 保存逐公司/ETF 的 `checked_until`、窗口、最新公告 ID/日期、来源入口及证据位置。证据和原始响应放 `orch/workpapers/announcement-track-YYYYMMDD/evidence/`。
- 唯一官方采集入口：本任务是持仓官方公告与 ETF 季报的唯一采集入口；每日 11:00 完成后，`自选股票新闻`（12:00）会消费本任务 `task.json`、`state.json` 中的水位及 `new_material_announcements`、`new_etf_material_notices`、`new_fund_quarterly_reports`。每轮须保持这些字段完整并原子写入读回；不得删除或改写历史轮次；接口失败时不得推进对应主体水位。
- 返回与边界：不读取、不伪造 manifest，不读取已停用旧账本 `records/scheduler/state.json`，不调用 `src/tasks/scheduler/ledger.py` 或 `codex queue`，不发送通知，不派生子任务。runner 的退出码与最终答复另存 `records/scheduler/runner/runs/<调度run_id>/run.json`。
- 中途退出：按已有 `state.json` 水位、来源清单和已归档原件哈希继续，不重复下载或改动已核记录；同一版本不重复计为新增。

## 通用纪律

- 先读本文件、`AGENTS.md`、[财报下载](../../../handbook/财报下载.md)相关章节和当前记录。Python 使用 `.venv/bin/python -B`。所有共享文件写入走官方锁和统一入口。
- 严格只读外部官网查询并礼貌限速。SEC EDGAR 先只读核对 `config/setting.json` 的 `SEC_USER_AGENT`；为空时严禁向 `sec.gov`/`data.sec.gov` 发请求，改用公司官方 IR 页面并在缺口注明「SEC_USER_AGENT 未配置」。
- 严禁写入 `data/` 正式财务库、`config/`、`records/scheduler/`、`/data/work/xiaobei`；不改动公司登记中除本任务明确允许外的操作项；不重启服务，不调用网站投递接口，不运行长音频 ASR 转录；需浏览器时遵守 `BROWSER_RUNTIME.md`。

## 已核官方入口与标识

引用出处见 `records/reviews/holdings-baseline-nt5-20261228/task.json`、`records/reviews/holdings-reg-top5-new-2026-12-28/task.json`、`records/reviews/etf-registry-tracking-20261228/task.json` 及 `src/tasks/watchlist_news/official_sources.json`。

- 港交所 HKEX `titleSearchServlet`（`https://www1.hkexnews.hk/search/titleSearchServlet.do`）stockId：心动公司 1000016859（02400）、腾讯控股 7609（00700）、中国太平 2282（00966）、亚盛医药 1000011006（06855）、再鼎医药 1000057951（09688）、泡泡玛特 1000068054（09992）、阿里巴巴 1000015694（09988）。
- 巨潮 CNINFO `hisAnnouncement/query`（`https://www.cninfo.com.cn/new/hisAnnouncement/query`）orgId：古井贡酒 `000596,gssz0000596`（column=szse，B 股 200596 共用主体）、藏格矿业 `000408,gssz0000408`（column=szse）。宝信软件 600845/900926 优先用上交所 `queryCompanyBulletin.do`（`productId=600845, securityType=0101, reportType2=LSGG, reportType=ALL`），巨潮沪市 `column=sse` 为补充。深市大 PDF 在巨潮 CDN 截断时改用深交所官网同一 annId 的 `https://disc.static.szse.cn`。
- 新氧 So-Young 官方 IR：`https://ir.soyoung.com/News-Releases` 与 `https://ir.soyoung.com/Quarterly-Results`。
- 港股创新药ETF 513120：GET `https://query.sse.com.cn/commonQuery.do`，参数 `isPagination=true`、`sqlId=COMMON_SSE_PL_JJXX_ETFGG_L`、`pageHelp.pageSize=50`、`pageHelp.pageNo=1`、`pageHelp.beginPage=1`、`pageHelp.cacheSize=1`、`pageHelp.endPage=5`、`SECURITY_CODE=513120`、`BEGIN_DATE=<近45天日期>`、`END_DATE=<今天>`、`DATE_DESC=1`，Header 带 `Referer: https://www.sse.com.cn/disclosure/fund/announcement/`；PDF 用 `https://static.sse.com.cn` + URL。
- 医疗器械ETF 159883：POST `https://www.szse.cn/api/disc/announcement/annList`，JSON body `{"seDate":["<近45天日期>","<今天>"],"channelCode":["fundinfoNotice_disc"],"stock":["159883"],"pageSize":50,"pageNum":1}`；PDF 用 `https://disc.static.szse.cn/download` + `attachPath`。

## 每轮步骤

1. 按独立运行段固定本轮截止、窗口、公司范围和记录目录。遍历 `records/companies/*.json`，两只 ETF（港股创新药ETF、医疗器械ETF）在下一节单独处理，其余公司按适用市场查询上一成功水位至本轮截止之间的官方公告列表。
2. 公司官方新公告核查：只关注与持有人投资判断相关的实质公告，包括定期业绩/季报/年报/中报、盈利预告或业绩快报、回购与分红派息、股本增发或股份变动、重大并购/合同/资产处置、监管问询处罚、药品审批或重大临床进展；股权激励常规授予、纯人事常规变动等常规公告除非有重大影响只列简表不入核心。记录官方标题、官方发布时间（当地官方时间）、市场、官方 URL 和官方公告编号。新出现的实质重大公告 PDF 单轮下载上限 12 份；下载后校验 PDF 头、页数、正文标题与日期，按[财报下载](../../../handbook/财报下载.md)的分类与来源清单锁规则归档到 `1财报/<公司目录>/` 对应目录，不把非定期公告伪装成季报文件。超出上限只记录官方链接和未下载原因。
3. 两只 ETF 的基金季报与公告核查：对照 `records/source_manifest/港股创新药ETF.json`、`records/source_manifest/医疗器械ETF.json` 与已有归档文件，检查近 45 天是否有尚未归档的新基金季报（`BULLETIN_TYPE=="季报"`，排除提示性公告；2026Q4 季报预计 2027 年 1 月中下旬披露，未到期不算缺失）或分红、清盘、重大变更公告。发现新季报且验证通过后，按现有 `1财报/<ETF目录>/<YYYYQn>/` 命名格式归档、更新来源清单，并在对应 ETF 的 `.md.lock` 锁内仅更新 `operations.下载` 的 `date`、`gap`、`reference` 为最新季报依据（保留其余 operations），通过 `company_registry` 校验。
4. 将本轮核查时间、覆盖接口、新发现公告列表、下载路径与哈希、未下载原因、失败与阻塞项写入本轮 `task.json`，将每家公司与 ETF 的最新成功水位、最新公告 ID/日期、来源入口和证据位置写入 `state.json`；写前按同目录 `.task.lock` 串行，原子保存并读回核对。
5. 最终答复用简洁中文（不超过 15 行）：标题行写「【持仓跟踪】新重大公告 X 条、新基金季报 Y 份」；有新增时逐条列公司、标题、官方日期、官方链接及已下载本地路径；无新增时两三行说明核查覆盖范围和下次重点窗口。不做买卖建议，不编造未核实事实，不打印任何凭据。
