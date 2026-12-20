import { useState } from "react";
import { get, toRecords } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import EquityChart from "../components/EquityChart.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";

const pct = (value) => (value == null ? "–" : `${(value * 100).toFixed(2)}%`);
const ymd = (value) => value.replaceAll("-", "");
const qs = (params) => {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => search.set(key, String(value)));
  return search.toString();
};
const daysAgo = (days) => {
  const date = new Date();
  date.setDate(date.getDate() - days);
  return date.toISOString().slice(0, 10);
};
// DataTable 从头部截断,逐日明细要预览最近行,先取尾部
const tailTable = (table, n) => ({ ...table, rows: table.rows.slice(-n) });

export default function ShortTermTab() {
  // 退出规则参数在三个区块间共享:榜单、回放、跟踪必须同一套口径
  const [exit, setExit] = useState({ hold_days: 5, atr_mult: 2 });
  const [scanForm, setScanForm] = useState({
    max_candidates: 15, high_window: 20, min_vol_ratio: 2,
    min_change: 2, max_change: 7, min_mv: 50,
  });
  const [record, setRecord] = useState(true);
  const [replayForm, setReplayForm] = useState({
    symbol: "", start: daysAgo(365), end: daysAgo(0),
  });
  const scanTask = useTask();
  const replayTask = useTask();
  const trackTask = useTask();

  const numSetter = (form, setForm) => (key) => (event) =>
    setForm({ ...form, [key]: Number(event.target.value) });
  const setScanParam = numSetter(scanForm, setScanForm);
  const setExitParam = numSetter(exit, setExit);

  const runScan = () =>
    scanTask.run(() =>
      get(`/scan?pause=0.3&record=${record}&${qs({ ...scanForm, ...exit })}`)
    );
  const runReplay = (symbol) => {
    const code = (symbol ?? replayForm.symbol).trim();
    if (!code) return;
    if (symbol && symbol !== replayForm.symbol) setReplayForm({ ...replayForm, symbol });
    return replayTask.run(() =>
      get(
        `/replay/${code}?start=${ymd(replayForm.start)}&end=${ymd(replayForm.end)}` +
          `&hold_days=${exit.hold_days}&atr_mult=${exit.atr_mult}`
      )
    );
  };
  const runTrack = () =>
    trackTask.run(() =>
      get(`/track?pause=0.3&hold_days=${exit.hold_days}&atr_mult=${exit.atr_mult}`)
    );

  const scanRecords = scanTask.data ? toRecords(scanTask.data.table) : [];
  const replayStats = replayTask.data?.stats;
  const overall = trackTask.data?.overall;

  return (
    <section>
      <div className="toolbar">
        <span className="muted">退出规则(三个区块共用)</span>
        <label>持有天数
          <input type="number" min="1" value={exit.hold_days} onChange={setExitParam("hold_days")} />
        </label>
        <label>ATR止损倍数
          <input type="number" min="0" step="0.5" value={exit.atr_mult} onChange={setExitParam("atr_mult")} />
        </label>
      </div>

      <h3 className="section-title">1. 今日突破候选(在线扫描,限流下约需 1 分钟)</h3>
      <div className="toolbar">
        <label>候选上限
          <input type="number" min="1" max="60" value={scanForm.max_candidates} onChange={setScanParam("max_candidates")} />
        </label>
        <label>新高窗口
          <input type="number" min="5" value={scanForm.high_window} onChange={setScanParam("high_window")} />
        </label>
        <label>量比≥
          <input type="number" min="0" step="0.5" value={scanForm.min_vol_ratio} onChange={setScanParam("min_vol_ratio")} />
        </label>
        <label>涨幅≥%
          <input type="number" value={scanForm.min_change} onChange={setScanParam("min_change")} />
        </label>
        <label>涨幅≤%
          <input type="number" value={scanForm.max_change} onChange={setScanParam("max_change")} />
        </label>
        <label>市值≥亿
          <input type="number" min="0" value={scanForm.min_mv} onChange={setScanParam("min_mv")} />
        </label>
        <label className="muted">
          <input type="checkbox" checked={record} onChange={(e) => setRecord(e.target.checked)} />
          记录信号
        </label>
        <button onClick={runScan} disabled={scanTask.loading}>开始扫描</button>
      </div>
      <Loading loading={scanTask.loading} />
      <ErrorNote error={scanTask.error} />
      {scanTask.data && !scanTask.loading && (
        scanRecords.length === 0 ? (
          <p className="muted">今日没有标的通过突破筛选,可放宽阈值或明日再扫。</p>
        ) : (
          <>
            <SummaryCards
              items={[
                ["入选候选", `${scanRecords.length} 只`],
                ["取数失败/历史不足", `${scanTask.data.skipped} 只`],
                ["写入信号日志", scanTask.data.recorded ? "是" : "否"],
              ]}
            />
            <div className="chips">
              {scanRecords.slice(0, 10).map((row) => (
                <button
                  key={row.symbol}
                  className="chip"
                  title="点击直接回放该标的"
                  onClick={() => runReplay(String(row.symbol))}
                >
                  {row.symbol} {row.name}
                </button>
              ))}
            </div>
            <DataTable table={scanTask.data.table} maxRows={20} />
          </>
        )
      )}

      <h3 className="section-title">2. 历史回放(验证榜单规则在该标的上的成色)</h3>
      <div className="toolbar">
        <label>代码
          <input
            value={replayForm.symbol}
            onChange={(e) => setReplayForm({ ...replayForm, symbol: e.target.value })}
            placeholder="600031"
            size="8"
          />
        </label>
        <label>起<input type="date" value={replayForm.start} onChange={(e) => setReplayForm({ ...replayForm, start: e.target.value })} /></label>
        <label>止<input type="date" value={replayForm.end} onChange={(e) => setReplayForm({ ...replayForm, end: e.target.value })} /></label>
        <button onClick={() => runReplay()} disabled={!replayForm.symbol.trim() || replayTask.loading}>
          运行回放
        </button>
      </div>
      <Loading loading={replayTask.loading} />
      <ErrorNote error={replayTask.error} />
      {replayTask.data && replayStats && (
        <>
          <SummaryCards
            items={[
              ["入场信号", replayStats.signals],
              ["完整回合", replayStats.trades],
              ["胜率", pct(replayStats.win_rate)],
              ["单笔均净", pct(replayStats.avg_net)],
              ["策略累计", pct(replayStats.strategy_return)],
              ["基准累计", pct(replayStats.benchmark_return)],
              ["超额", pct(replayStats.strategy_return - replayStats.benchmark_return)],
              ["涨跌停口径", `${replayStats.price_limit_used}%`],
            ]}
          />
          {replayStats.trades === 0 && <p className="muted">区间内无完整回合,统计仅供参考。</p>}
          <EquityChart table={replayTask.data.table} />
          <h4>买卖回合</h4>
          <DataTable table={replayTask.data.trades} maxRows={20} />
          <h4>逐日明细(最近 15 行)</h4>
          <DataTable table={tailTable(replayTask.data.table, 15)} maxRows={15} />
        </>
      )}

      <h3 className="section-title">3. 信号日志跟踪(paper tracking)</h3>
      <div className="toolbar">
        <button onClick={runTrack} disabled={trackTask.loading}>跟踪信号日志</button>
        <span className="muted">读取服务端 data/processed/signals_log.csv,需扫描时勾选「记录信号」</span>
      </div>
      <Loading loading={trackTask.loading} />
      <ErrorNote error={trackTask.error} />
      {trackTask.data && overall && (
        <>
          <SummaryCards
            items={[
              ["信号总数", overall.total],
              ["已完成", overall.completed],
              ["持仓中", overall.holding],
              ["数据缺失", overall.missing_data],
              ["胜率", pct(overall.win_rate)],
              ["单笔均净", pct(overall.avg_net)],
              ["净收益中位数", pct(overall.median_net)],
            ]}
          />
          {overall.completed > 0 && <DataTable table={trackTask.data.monthly} maxRows={24} />}
          <h4>逐信号明细</h4>
          <DataTable table={trackTask.data.results} maxRows={30} />
        </>
      )}
    </section>
  );
}
