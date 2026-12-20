import { useEffect, useState } from "react";
import { get, post } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";

const mb = (bytes) => `${(bytes / 1e6).toFixed(2)} MB`;

function describeDbResult({ action, result }) {
  if (action === "init")
    return `数据库${result.created ? "已创建" : "已存在"}:schema v${result.status.schema_version},共 ${
      Object.keys(result.status.row_counts).length
    } 张表`;
  if (action === "backup") return `已备份:${result.path}(${mb(result.size_bytes)})`;
  if (action === "manifest")
    return `数据版本 #${result.manifest_id}:${result.content_hash.slice(0, 16)}…${
      result.snapshot_path ? `,快照副本 ${result.snapshot_path}` : ""
    }`;
  if (action === "sync-ledger")
    return `台账镜像:新增 ${result.synced} 笔,跳过 ${result.skipped} 笔,现金 ${(
      result.cash_fen / 100
    ).toFixed(2)} 元`;
  if (action === "verify")
    return result.status === "complete"
      ? `✅ 已标记:日线数据完整至 ${result.end}(校验 #${result.verify_id},${result.mode} 模式,全历史 ${result.start}~${result.end},检查 ${result.checked} 只)`
      : `⚠️ 未标记完整(已扫全历史 ${result.start}~${result.end},检查 ${result.checked} 只):缺口 ${result.gap_count} 天,无历史 ${result.no_history_count} 只,差异 ${result.mismatch_count} 处。补近期用「补齐近期缺口」;全量逐股校验/修复用「全量在线校验」`;
  return JSON.stringify(result);
}

function Panel({ title, action, children }) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h3>{title}</h3>
        {action}
      </div>
      {children}
    </div>
  );
}


export default function DataTab() {
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState(null);
  const [issues, setIssues] = useState(null);
  const [period, setPeriod] = useState("20250930");
  const [dividendSymbol, setDividendSymbol] = useState("600031");
  const [manifestSnapshot, setManifestSnapshot] = useState(true);
  const [issueFilter, setIssueFilter] = useState({ symbol: "", status: "" });
  const [browser, setBrowser] = useState({ table: "daily_prices", symbol: "", offset: 0 });
  const ingestTask = useTask();
  const dbTask = useTask();
  const browseTask = useTask();
  const ignoreTask = useTask();
  const [collect, setCollect] = useState(null);
  const [collectMsg, setCollectMsg] = useState(null);
  const [collectError, setCollectError] = useState(null);
  const [collectBusy, setCollectBusy] = useState(false);
  const [catchupDays, setCatchupDays] = useState("10");
  const [verifyOnline, setVerifyOnline] = useState(false);
  const [verifyRepair, setVerifyRepair] = useState(false);
  const [ignoreType, setIgnoreType] = useState("");
  const [ignorePrefix, setIgnorePrefix] = useState("");
  const [ignoreDryRun, setIgnoreDryRun] = useState(true);

  const loadIssues = async (filter) => {
    const params = new URLSearchParams({ limit: "50" });
    if (filter.symbol.trim()) params.set("symbol", filter.symbol.trim());
    if (filter.status) params.set("status", filter.status);
    setIssues(await get(`/db/issues?${params}`));
  };

  const refresh = async () => {
    try {
      const data = await get("/db/status");
      setStatus(data);
      setStatusError(null);
      await loadIssues(issueFilter);
    } catch (error) {
      setStatus(null);
      setIssues(null);
      setStatusError(error.message);
    }
  };
  const pollCollect = async () => {
    try {
      const info = await get("/collect/status");
      setCollect(info);
      return info;
    } catch (error) {
      setCollectError(error.message);
      return null;
    }
  };

  useEffect(() => {
    refresh();
    pollCollect();
  }, []);

  useEffect(() => {
    if (!collect?.running) return undefined;
    const timer = setInterval(pollCollect, 3000);
    return () => clearInterval(timer);
  }, [collect?.running]);

  const startCollect = async () => {
    setCollectBusy(true);
    setCollectError(null);
    try {
      const res = await post("/collect?once=true");
      setCollectMsg(`已启动后台更新(PID ${res.pid}),正在更新今日数据…`);
    } catch (error) {
      if (error.message.includes("已在运行")) {
        setCollectMsg("采集器已在运行,数据正在自动更新,下方为实时进度。");
      } else {
        setCollectError(error.message);
      }
    }
    await pollCollect();
    setCollectBusy(false);
  };

  const startCatchup = async () => {
    setCollectBusy(true);
    setCollectError(null);
    const days = Math.max(1, Number.parseInt(catchupDays, 10) || 10);
    try {
      const res = await post(`/collect?catchup_days=${days}`);
      setCollectMsg(`已启动后台补漏(PID ${res.pid}),只补最近 ${days} 天窗口内有缺口的股票…`);
    } catch (error) {
      if (error.message.includes("已在运行")) {
        setCollectMsg("采集器已在运行,数据正在自动更新,下方为实时进度。");
      } else {
        setCollectError(error.message);
      }
    }
    await pollCollect();
    setCollectBusy(false);
  };

  const startDividends = async () => {
    setCollectBusy(true);
    setCollectError(null);
    try {
      const res = await post("/collect?dividends=true");
      setCollectMsg(`已启动全市场分红采集(PID ${res.pid}),约 1 小时,进度持续保存,可离开页面…`);
    } catch (error) {
      if (error.message.includes("已在运行")) {
        setCollectMsg("分红采集已在运行,下方为实时进度;它可与日线采集并行。");
      } else {
        setCollectError(error.message);
      }
    }
    await pollCollect();
    setCollectBusy(false);
  };

  const stopCollect = async () => {
    setCollectBusy(true);
    try {
      const res = await post("/collect/stop");
      setCollectMsg(
        res.stopped
          ? `已停止(PID ${(res.pids ?? [res.pid]).join(", ")}),进度已保存。`
          : "采集器未在运行。"
      );
    } catch (error) {
      setCollectError(error.message);
    }
    await pollCollect();
    setCollectBusy(false);
  };

  const startVerify = async () => {
    setCollectBusy(true);
    setCollectError(null);
    try {
      const res = await post(`/collect?verify_sample=0&verify_repair=${verifyRepair}`);
      setCollectMsg(
        `已启动全量在线校验(PID ${res.pid})${verifyRepair ? ",并修复缺口/差异" : ""},覆盖全历史,进度见「数据更新」日志,可离开页面。`
      );
    } catch (error) {
      if (error.message.includes("已在运行")) {
        setCollectMsg("已有后台任务在运行(采集或校验),进度见「数据更新」日志;先停止再启动新任务。");
      } else {
        setCollectError(error.message);
      }
    }
    await pollCollect();
    setCollectBusy(false);
  };

  const runIngest = (dataset, query = "") =>
    ingestTask.run(async () => {
      const summary = await post(`/ingest/${dataset}${query}`);
      await refresh();
      return { dataset, summary };
    });

  const runDb = (action, query = "") =>
    dbTask.run(async () => {
      const result = await post(`/db/${action}${query}`);
      await refresh();
      return { action, result };
    });

  const runIgnore = () =>
    ignoreTask.run(async () => {
      const params = new URLSearchParams();
      if (ignoreType) params.set("issue_type", ignoreType);
      if (ignorePrefix.trim()) params.set("symbol_prefix", ignorePrefix.trim());
      if (ignoreDryRun) params.set("dry_run", "true");
      const result = await post(`/db/issues/ignore?${params}`);
      await refresh();
      return result;
    });

  const loadTable = (next) => {
    setBrowser(next);
    browseTask.run(() => {
      const params = new URLSearchParams({ limit: "50", offset: String(next.offset) });
      if (next.symbol.trim()) params.set("symbol", next.symbol.trim());
      return get(`/db/table/${next.table}?${params}`);
    });
  };

  const coverageTable = status
    ? {
        columns: ["数据集", "起始", "截止", "股票数"],
        rows: Object.entries(status.coverage).map(([table, span]) => [
          table, span.start, span.end, span.symbols,
        ]),
      }
    : null;
  const countsTable = status
    ? {
        columns: ["表", "行数"],
        rows: Object.entries(status.row_counts).filter(([, count]) => count > 0),
      }
    : null;

  return (
    <section>
      <Panel
        title="仓库概览"
        action={
          <button onClick={refresh} disabled={ingestTask.loading}>
            刷新
          </button>
        }
      >
        <ErrorNote error={statusError} />
        {status ? (
          <SummaryCards
            items={[
              ["库大小", mb(status.size_bytes)],
              ["Schema 版本", `v${status.schema_version}`],
              ["股票数", String(status.row_counts.symbols ?? 0)],
              ["未解决问题", String(status.unresolved_issues)],
              ["日线完整至", status.verified_until ?? "未校验"],
            ]}
          />
        ) : (
          !statusError && <p className="muted">正在读取数据库状态…</p>
        )}
      </Panel>

      <div className="panel-stack">
        <Panel
          title="数据更新"
          action={
            collect?.running ? (
              <span className="muted">
                运行中
                {collect.collect_pid ? ` 采集 PID ${collect.collect_pid}` : ""}
                {collect.dividends_pid ? ` 分红 PID ${collect.dividends_pid}` : ""}
              </span>
            ) : null
          }
        >
          <div className="toolbar">
            <button onClick={startCollect} disabled={collectBusy}>
              一键更新今日数据
            </button>
            <button onClick={startCatchup} disabled={collectBusy}>
              补齐近期缺口
            </button>
            <button onClick={startDividends} disabled={collectBusy}>
              全市场分红采集
            </button>
            <button onClick={stopCollect} disabled={collectBusy || !collect?.running}>
              停止
            </button>
            <label>
              回看
              <input
                type="number"
                min="1"
                style={{ width: 56 }}
                value={catchupDays}
                onChange={(e) => setCatchupDays(e.target.value)}
              />
              天
            </label>
          </div>
          <p className="muted hint">
            每天点「一键更新」;漏更几天用「补齐缺口」,只补窗口内缺口;「全市场分红采集」
            约 1 小时(每周/月跑一次即可),可与日线采集并行;「停止」会停掉正在跑的后台任务。
            进度持续保存,可离开页面。
          </p>
          {collectMsg && <p className="muted">{collectMsg}</p>}
          <ErrorNote error={collectError} />
          {collect?.daily_job && (
            <p className="muted">
              日线 #{collect.daily_job.job_id}:{collect.daily_job.status},成功{" "}
              {collect.daily_job.success}/{collect.daily_job.total},失败 {collect.daily_job.failed}
            </p>
          )}
          {collect?.dividends_job && (
            <p className="muted">
              分红 #{collect.dividends_job.job_id}:{collect.dividends_job.status},成功{" "}
              {collect.dividends_job.success}/{collect.dividends_job.total},失败{" "}
              {collect.dividends_job.failed}
            </p>
          )}
          {collect?.log_tail?.length > 0 && (
            <pre className="log">{collect.log_tail.join("\n")}</pre>
          )}
        </Panel>

        <Panel title="数据库维护">
          <div className="toolbar">
            <button onClick={() => runDb("init")} disabled={dbTask.loading}>
              建库建表
            </button>
            <button onClick={() => runDb("sync-ledger")} disabled={!status || dbTask.loading}>
              台账镜像
            </button>
            <button onClick={() => runDb("backup")} disabled={!status || dbTask.loading}>
              在线备份
            </button>
            <button
              onClick={() => runDb("manifest", `?snapshot=${manifestSnapshot}`)}
              disabled={!status || dbTask.loading}
            >
              数据版本指纹
            </button>
            <label className="check">
              <input
                type="checkbox"
                checked={manifestSnapshot}
                onChange={(e) => setManifestSnapshot(e.target.checked)}
              />
              存整库快照
            </label>
            <button
              onClick={() => runDb("verify", `?online=${verifyOnline}&sample=10`)}
              disabled={!status || dbTask.loading}
            >
              校验完整性
            </button>
            <label className="check">
              <input
                type="checkbox"
                checked={verifyOnline}
                onChange={(e) => setVerifyOnline(e.target.checked)}
              />
              在线抽样
            </label>
            <button onClick={startVerify} disabled={collectBusy || !status}>
              全量在线校验(后台)
            </button>
            <label className="check">
              <input
                type="checkbox"
                checked={verifyRepair}
                onChange={(e) => setVerifyRepair(e.target.checked)}
              />
              修复缺口/差异
            </label>
          </div>
          <p className="muted hint">
            逐股比对接口、覆盖全历史(含无历史股),可选修复;耗时较长,进度见「数据更新」日志,可随时「停止」。
          </p>
          <Loading loading={dbTask.loading} />
          <ErrorNote error={dbTask.error} />
          {dbTask.data && (
            <p
              className="muted"
              style={
                dbTask.data.action === "verify"
                  ? {
                      fontSize: 13,
                      color: dbTask.data.result.status === "complete" ? "#7ec97e" : "#e6c07b",
                    }
                  : undefined
              }
            >
              {describeDbResult(dbTask.data)}
            </p>
          )}
        </Panel>

        <Panel title="单项入库">
          <div className="toolbar">
            <button onClick={() => runIngest("stocks")} disabled={ingestTask.loading}>
              股票列表
            </button>
            <button onClick={() => runIngest("calendar")} disabled={ingestTask.loading}>
              交易日历
            </button>
            <button onClick={() => runIngest("snapshot")} disabled={ingestTask.loading}>
              今日快照
            </button>
            <label>
              报告期
              <input value={period} onChange={(e) => setPeriod(e.target.value)} />
            </label>
            <button
              onClick={() => runIngest("earnings", `?period=${period.trim()}`)}
              disabled={ingestTask.loading}
            >
              入库财务横截面
            </button>
            <label>
              分红代码
              <input value={dividendSymbol} onChange={(e) => setDividendSymbol(e.target.value)} />
            </label>
            <button
              onClick={() => runIngest("dividends", `?symbol=${dividendSymbol.trim()}`)}
              disabled={ingestTask.loading}
            >
              入库分红(单股)
            </button>
          </div>
          <p className="muted hint">
            日常用「一键更新」即可。全市场日线 / 分红 / 多年历史回填很慢,请用 CLI:
            quant ingest daily --all、quant ingest dividends --all。
          </p>
          <Loading loading={ingestTask.loading} />
          <ErrorNote error={ingestTask.error} />
          {ingestTask.data && (
            <p className="muted">
              {ingestTask.data.dataset} 入库完成:{JSON.stringify(ingestTask.data.summary)}
            </p>
          )}
        </Panel>
      </div>

      {status && (
        <>
          <div className="panel-grid">
            <Panel title="覆盖区间">
              <DataTable table={coverageTable} />
            </Panel>
            <Panel title="各表行数">
              <DataTable table={countsTable} />
            </Panel>
          </div>

          <Panel title="浏览数据表">
            <div className="toolbar">
              <select
                value={browser.table}
                onChange={(e) => loadTable({ ...browser, table: e.target.value, offset: 0 })}
              >
                {Object.entries(status.row_counts).map(([table, rows]) => (
                  <option key={table} value={table}>
                    {table}({rows} 行)
                  </option>
                ))}
              </select>
              <input
                placeholder="按代码过滤,如 600031"
                value={browser.symbol}
                onChange={(e) => setBrowser({ ...browser, symbol: e.target.value })}
              />
              <button onClick={() => loadTable({ ...browser, offset: 0 })} disabled={browseTask.loading}>
                查询
              </button>
              <button
                onClick={() => loadTable({ ...browser, offset: Math.max(0, browser.offset - 50) })}
                disabled={browseTask.loading || browser.offset === 0}
              >
                上一页
              </button>
              <button
                onClick={() => loadTable({ ...browser, offset: browser.offset + 50 })}
                disabled={
                  browseTask.loading ||
                  !browseTask.data ||
                  browser.offset + 50 >= browseTask.data.total
                }
              >
                下一页
              </button>
              {browseTask.data && (
                <span className="muted">
                  第 {browseTask.data.total ? browseTask.data.offset + 1 : 0}–
                  {Math.min(browseTask.data.offset + 50, browseTask.data.total)} 行,共{" "}
                  {browseTask.data.total} 行
                </span>
              )}
            </div>
            <Loading loading={browseTask.loading} />
            <ErrorNote error={browseTask.error} />
            {browseTask.data &&
              (browseTask.data.table.rows.length ? (
                <DataTable table={browseTask.data.table} />
              ) : (
                <p className="muted">该表(或过滤条件下)没有数据。</p>
              ))}
          </Panel>

          <Panel title="数据质量问题">
            <div className="toolbar">
              <input
                placeholder="按代码过滤,如 600031"
                value={issueFilter.symbol}
                onChange={(e) => setIssueFilter({ ...issueFilter, symbol: e.target.value })}
              />
              <select
                value={issueFilter.status}
                onChange={(e) => setIssueFilter({ ...issueFilter, status: e.target.value })}
              >
                <option value="">全部状态</option>
                <option value="unresolved">unresolved</option>
                <option value="resolved">resolved</option>
                <option value="ignored">ignored</option>
              </select>
              <button onClick={() => loadIssues(issueFilter).catch((e) => setStatusError(e.message))}>
                筛选(最近 50 条)
              </button>
            </div>
            <div className="toolbar">
              <select value={ignoreType} onChange={(e) => setIgnoreType(e.target.value)}>
                <option value="">全部类型</option>
                <option value="revision">revision(行情修订)</option>
                <option value="fetch_failed">fetch_failed(取数失败)</option>
                <option value="invalid_rows">invalid_rows(坏行)</option>
                <option value="value_mismatch">value_mismatch(值差异)</option>
                <option value="extra_rows">extra_rows(多行)</option>
              </select>
              <input
                placeholder="代码前缀,如 920(北交所)"
                value={ignorePrefix}
                onChange={(e) => setIgnorePrefix(e.target.value)}
              />
              <label className="check">
                <input
                  type="checkbox"
                  checked={ignoreDryRun}
                  onChange={(e) => setIgnoreDryRun(e.target.checked)}
                />
                仅预览
              </label>
              <button
                onClick={runIgnore}
                disabled={ignoreTask.loading || (!ignoreType && !ignorePrefix.trim())}
              >
                {ignoreDryRun ? "预览匹配" : "一键忽略"}
              </button>
            </div>
            <Loading loading={ignoreTask.loading} />
            <ErrorNote error={ignoreTask.error} />
            {ignoreTask.data && (
              <p className="muted">
                {ignoreTask.data.dry_run
                  ? `预览:匹配 ${ignoreTask.data.matched} 条未解决问题(未修改)。取消「仅预览」再点即可忽略。`
                  : `已忽略 ${ignoreTask.data.ignored} 条质量问题,未解决计数已更新。`}
              </p>
            )}
            {issues && issues.rows.length ? (
              <DataTable table={issues} />
            ) : (
              <p className="muted">没有记录在案的质量问题。</p>
            )}
          </Panel>
        </>
      )}

      <details className="panel help">
        <summary>页面说明(点开展开,给普通人看的)</summary>
        <div className="help-grid">
          <div>
            <h4>数据更新</h4>
            <p className="muted">
              「一键更新」后台补齐今天全市场数据(名单/日历/日线/快照),首次很久,之后每天很快。「补齐缺口」只补最近
              N 天缺的部分。「停止」干净停下,进度保留。
            </p>
          </div>
          <div>
            <h4>数据库维护</h4>
            <p className="muted">
              建库建表=首次创建;台账镜像=把实盘账本复制进库;在线备份=整库副本;数据版本指纹=数据哈希(回测可比);校验完整性=查日线有没有漏天(已扫全历史),在线抽样会跟接口核对;全量在线校验=后台逐股比对接口并可修复全部缺口/无历史,耗时较长。
            </p>
          </div>
          <div>
            <h4>单项入库</h4>
            <p className="muted">
              分开搬单项数据,日常用一键即可。快照只有当天能拿到,过期补不回。报告期如 20250930=2025 三季报。
            </p>
          </div>
          <div>
            <h4>概览卡片</h4>
            <p className="muted">
              库大小/结构版本/股票数/未解决问题(留痕异常,非数据坏了)/日线完整至(最近校验通过的截止日)。
            </p>
          </div>
          <div>
            <h4>覆盖区间 / 各表行数</h4>
            <p className="muted">
              每类数据从哪天到哪天、覆盖多少只;每个表存了多少行。中间有没有洞要用「校验完整性」查。
            </p>
          </div>
          <div>
            <h4>浏览数据表</h4>
            <p className="muted">选表 + 按代码过滤,每页 50 行翻页看原始数据。</p>
          </div>
          <div>
            <h4>数据质量问题</h4>
            <p className="muted">
              下载异常留痕(不删数据)。先筛选查看;确认无害后选类型+可选前缀,勾「仅预览」先数条数,取消再点「一键忽略」。revision
              多为复权漂移可忽略;fetch_failed 北交所常下不到可忽略。
            </p>
          </div>
        </div>
        <p className="muted">
          日常三步:每天点「一键更新」;每周「校验完整性」+ 忽略无害问题;大批量下载后「在线备份」。详见
          docs/WEB_DATA_GUIDE.md。
        </p>
      </details>
    </section>
  );
}
