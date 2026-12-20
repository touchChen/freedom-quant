import { useEffect, useState } from "react";
import { get, post } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";

const pct = (value) => (value == null ? "–" : `${(value * 100).toFixed(2)}%`);
const num = (value, digits = 2) => (value == null ? "–" : Number(value).toFixed(digits));

const STRATEGY_LABEL = {
  factor_rank: "因子排名",
  momentum: "动量趋势",
  ma_cross: "均线多头",
};

function parseLines(text) {
  const out = {};
  for (const line of text.split("\n")) {
    const [name, value] = line.split("=");
    if (!name?.trim() || value == null || value === "") continue;
    const trimmed = value.trim();
    if (trimmed === "true" || trimmed === "false") out[name.trim()] = trimmed === "true";
    else if (!Number.isNaN(Number(trimmed))) out[name.trim()] = Number(trimmed);
    else out[name.trim()] = trimmed;
  }
  return out;
}

function PickPanel({ name, result, task, onRefresh, selected, onToggle }) {
  const entries = result?.entries || [];
  return (
    <div className="panel">
      <div className="panel-head">
        <strong>{STRATEGY_LABEL[name] || name}</strong>
        <span className="muted">{name}</span>
        <button onClick={() => onRefresh(name, Boolean(result))} disabled={task.loading}>
          {result ? "刷新" : "加载"}
        </button>
      </div>
      {result && (
        <p className="muted" style={{ margin: "0 0 8px" }}>
          {result.cached ? "读归档" : "新计算"} · {result.created_at ?? ""}
        </p>
      )}
      <Loading loading={task.loading} />
      <ErrorNote error={task.error} />
      {entries.length === 0 ? (
        !task.loading && (
          <p className="muted">
            {result ? "当前无推荐" : "未加载:点右上「加载」(有当日归档则秒回,否则计算)"}
          </p>
        )
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>选</th>
                <th>代码</th>
                <th>名称</th>
                <th>评分</th>
                <th>收盘</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((row) => {
                const key = `${name}:${row.symbol}`;
                const checked = selected.some((item) => item.key === key);
                return (
                  <tr key={key}>
                    <td>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => onToggle({ key, strategy: name, symbol: row.symbol, name: row.name })}
                      />
                    </td>
                    <td>{row.symbol}</td>
                    <td title={`${row.industry ?? ""} · ${row.reason ?? ""}`}>{row.name ?? "–"}</td>
                    <td>{num(row.score, 3)}</td>
                    <td>{num(row.close)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export default function StrategyTab() {
  const [strategies, setStrategies] = useState([]);
  const [picks, setPicks] = useState({});
  const [selected, setSelected] = useState([]);
  const [historyForm, setHistoryForm] = useState({ strategy: "", start: "", end: "" });
  const [top, setTop] = useState("10");
  const [lookback, setLookback] = useState("120");
  const [weights, setWeights] = useState("roe=0.6\nrevenue_yoy=0.4");
  const [name, setName] = useState("factor_rank");
  const [form, setForm] = useState({
    start: "2024-06-03", end: "2025-06-01", cash: "100000", maxPositions: "5",
    rebalanceDays: "5", universe: "", benchmark: "", params: "neutralize=true\ntop=5",
    stopLoss: "0.08", takeProfit: "0.20", dividends: true,
  });
  const listTask = useTask();
  const evalTask = useTask();
  const compareTask = useTask();
  const historyTask = useTask();
  const factorTask = useTask();
  const momentumTask = useTask();
  const maTask = useTask();
  const pickTasks = { factor_rank: factorTask, momentum: momentumTask, ma_cross: maTask };

  const loadOne = (name, refresh = false) =>
    pickTasks[name].run(async () => {
      const data = await post("/strategy/picks", {
        strategy: name,
        top: Number(top),
        lookback: Number(lookback),
        weights: parseLines(weights),
        refresh,
      });
      const result = data.strategies[0];
      setPicks((prev) => ({ ...prev, [name]: result }));
      return result;
    });

  const loadHistory = () =>
    historyTask.run(() => {
      const query = new URLSearchParams({ limit: "500" });
      if (historyForm.strategy) query.set("strategy", historyForm.strategy);
      if (historyForm.start.trim()) query.set("start", historyForm.start.trim());
      if (historyForm.end.trim()) query.set("end", historyForm.end.trim());
      return get(`/strategy/picks/history?${query.toString()}`);
    });

  useEffect(() => {
    listTask.run(async () => {
      const data = await get("/strategies");
      setStrategies(data.strategies);
      return data;
    });
  }, []);

  const toggle = (item) =>
    setSelected((prev) =>
      prev.some((x) => x.key === item.key) ? prev.filter((x) => x.key !== item.key) : [...prev, item]
    );

  const setField = (key) => (e) => setForm({ ...form, [key]: e.target.value });

  const buildBody = (strategyName) => {
    const params = parseLines(form.params);
    if (strategyName === "factor_rank") {
      const w = parseLines(weights);
      if (Object.keys(w).length) params.weights = w;
    }
    if (strategyName === "ma_cross") {
      const first = form.universe.split(",").map((s) => s.trim()).filter(Boolean)[0];
      params.symbol = first || "600031";
    }
    const body = {
      name: strategyName, params, start: form.start, end: form.end,
      cash: Number(form.cash), max_positions: Number(form.maxPositions),
      rebalance_days: Number(form.rebalanceDays),
      stop_loss: Number(form.stopLoss), take_profit: Number(form.takeProfit),
      dividends: form.dividends,
    };
    const universe = form.universe.split(",").map((s) => s.trim()).filter(Boolean);
    if (universe.length) body.universe = universe;
    if (form.benchmark.trim()) body.benchmark = form.benchmark.trim();
    return body;
  };

  const evaluate = () => evalTask.run(() => post("/strategy/evaluate", buildBody(name)));
  const compare = () =>
    compareTask.run(async () => {
      const rows = [];
      for (const item of strategies) {
        const data = await post("/strategy/evaluate", buildBody(item.name));
        rows.push({ strategy: item.name, ...data.metrics });
      }
      rows.sort((a, b) => (b.sharpe ?? -Infinity) - (a.sharpe ?? -Infinity));
      const columns = ["strategy", "total_return", "annual_return", "max_drawdown", "sharpe", "win_rate", "turnover", "round_trips"];
      return { columns, rows: rows.map((row) => columns.map((c) => row[c] ?? null)) };
    });

  const metrics = evalTask.data?.metrics;

  return (
    <section>
      <h3>按策略选股</h3>
      <p className="muted">
        打开本页不自动计算:点各面板「加载」才触发该策略(有当日归档直接秒回,
        没有才计算);已加载后点「刷新」强制重算。结果按日留痕,可在下方
        「历史选股记录」回看。勾选即加入已选股票。
      </p>
      <div className="toolbar">
        <label>每策略前 N<input type="number" min="1" max="100" value={top} onChange={(e) => setTop(e.target.value)} /></label>
        <label>动量回看(交易日)<input type="number" min="21" value={lookback} onChange={(e) => setLookback(e.target.value)} /></label>
        {picks.factor_rank && (
          <span className="muted">决策日 {picks.factor_rank.day} · 全市场 {picks.factor_rank.universe_size} 只</span>
        )}
      </div>
      <label className="block">
        因子权重(用于因子排名,每行 因子=权重,负权重越小越好;改参数后点对应面板「刷新」生效)
        <textarea rows={2} value={weights} onChange={(e) => setWeights(e.target.value)} />
      </label>
      <div className="panel-grid">
        {Object.keys(pickTasks).map((name) => (
          <PickPanel
            key={name}
            name={name}
            result={picks[name]}
            task={pickTasks[name]}
            onRefresh={(target, force) => loadOne(target, force)}
            selected={selected}
            onToggle={toggle}
          />
        ))}
      </div>
      {selected.length > 0 && (
        <>
          <h3>已选股票({selected.length})</h3>
          <div className="toolbar">
            {selected.map((item) => (
              <span key={item.key} className="chip">
                {item.name ?? item.symbol}
                <em className="muted"> · {STRATEGY_LABEL[item.strategy] || item.strategy}</em>
                <button className="chip-x" onClick={() => toggle(item)}>×</button>
              </span>
            ))}
            <button onClick={() => setSelected([])}>清空</button>
          </div>
        </>
      )}

      <details className="help">
        <summary>历史选股记录(每日归档,展开)</summary>
        <div className="toolbar">
          <label>
            策略
            <select
              value={historyForm.strategy}
              onChange={(e) => setHistoryForm({ ...historyForm, strategy: e.target.value })}
            >
              <option value="">全部</option>
              {Object.keys(STRATEGY_LABEL).map((key) => (
                <option key={key} value={key}>{STRATEGY_LABEL[key]}</option>
              ))}
            </select>
          </label>
          <label>开始<input placeholder="YYYY-MM-DD" value={historyForm.start} onChange={(e) => setHistoryForm({ ...historyForm, start: e.target.value })} /></label>
          <label>结束<input placeholder="YYYY-MM-DD" value={historyForm.end} onChange={(e) => setHistoryForm({ ...historyForm, end: e.target.value })} /></label>
          <button onClick={loadHistory} disabled={historyTask.loading}>查询记录</button>
        </div>
        <Loading loading={historyTask.loading} />
        <ErrorNote error={historyTask.error} />
        {historyTask.data && <DataTable table={historyTask.data} maxRows={100} />}
      </details>

      <details className="help">
        <summary>历史评估与对比(展开)</summary>
        <div className="toolbar">
          <label>
            策略
            <select value={name} onChange={(e) => setName(e.target.value)}>
              {strategies.map((item) => (
                <option key={item.name} value={item.name}>{item.name}</option>
              ))}
            </select>
          </label>
          <label>开始<input value={form.start} onChange={setField("start")} /></label>
          <label>结束<input value={form.end} onChange={setField("end")} /></label>
          <label>初始现金<input type="number" value={form.cash} onChange={setField("cash")} /></label>
          <label>仓位数<input type="number" min="1" value={form.maxPositions} onChange={setField("maxPositions")} /></label>
          <label>调仓间隔<input type="number" min="1" value={form.rebalanceDays} onChange={setField("rebalanceDays")} /></label>
          <label>止损<input type="number" step="0.01" min="0" value={form.stopLoss} onChange={setField("stopLoss")} /></label>
          <label>止盈<input type="number" step="0.01" min="0" value={form.takeProfit} onChange={setField("takeProfit")} /></label>
          <label className="check">
            <input type="checkbox" checked={form.dividends} onChange={(e) => setForm({ ...form, dividends: e.target.checked })} />
            计入分红与红利税
          </label>
        </div>
        <div className="toolbar">
          <label>股票池(逗号分隔,留空全市场)<input style={{ width: 220 }} value={form.universe} onChange={setField("universe")} /></label>
          <label>基准代码<input value={form.benchmark} onChange={setField("benchmark")} /></label>
          <button onClick={evaluate} disabled={evalTask.loading}>评估该策略</button>
          <button onClick={compare} disabled={compareTask.loading || !strategies.length}>对比全部策略</button>
        </div>
        <label className="block">
          策略参数(每行 参数=值)
          <textarea rows={2} value={form.params} onChange={setField("params")} />
        </label>
        <Loading loading={evalTask.loading || compareTask.loading} />
        <ErrorNote error={evalTask.error || compareTask.error} />
        {metrics && (
          <>
            <SummaryCards
              items={[
                ["总收益", pct(metrics.total_return)],
                ["年化", pct(metrics.annual_return)],
                ["最大回撤", pct(metrics.max_drawdown)],
                ["夏普", num(metrics.sharpe)],
                ["胜率", pct(metrics.win_rate)],
                ["年换手", num(metrics.turnover)],
                ["回合数", String(metrics.round_trips ?? 0)],
                ["超额收益", pct(metrics.excess_return)],
                ["分红收入", num(metrics.dividend_income)],
                ["红利税", num(metrics.dividend_tax)],
              ]}
            />
            <h3>净值曲线</h3>
            <DataTable table={evalTask.data.nav} maxRows={60} />
            <h3>交易回合(净盈亏含费用与分红净额)</h3>
            <DataTable table={evalTask.data.trades} maxRows={50} />
            {evalTask.data.dividends?.rows?.length > 0 && (
              <>
                <h3>分红除权事件(现金入账 + 送转扩股)</h3>
                <DataTable table={evalTask.data.dividends} maxRows={50} />
              </>
            )}
          </>
        )}
        {compareTask.data && (
          <>
            <h3>策略对比(按夏普降序)</h3>
            <DataTable table={compareTask.data} />
          </>
        )}
      </details>
    </section>
  );
}
