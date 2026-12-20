import { useEffect, useState } from "react";
import { get, post, toRecords } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading, SummaryCards } from "../components/Feedback.jsx";

function toTable(list) {
  if (!list || !list.length) return { columns: [], rows: [] };
  const columns = [...new Set(list.flatMap((item) => Object.keys(item)))];
  return { columns, rows: list.map((item) => columns.map((c) => item[c] ?? null)) };
}

const yuan = (value) => `${Number(value).toFixed(2)} 元`;

export default function AccountTab() {
  const [account, setAccount] = useState(null);
  const [accountError, setAccountError] = useState(null);
  const [cash, setCash] = useState("100000");
  const [fill, setFill] = useState({
    side: "buy", symbol: "", shares: "", price: "", date: "", fee: "",
  });
  const [params, setParams] = useState({
    maxPositions: "5", stopLoss: "8", takeProfit: "20", weights: "roe=0.6\nrevenue_yoy=0.4",
    period: "", sellWeak: "50", neutralize: true,
  });
  const initTask = useTask();
  const fillTask = useTask();
  const planTask = useTask();

  const refresh = async () => {
    try {
      setAccount(await get("/account"));
      setAccountError(null);
    } catch (error) {
      setAccount(null);
      setAccountError(error.message);
    }
  };
  useEffect(() => {
    refresh();
  }, []);

  const init = async () => {
    const data = await initTask.run(() => post("/account/init", { cash: Number(cash) }));
    if (data) {
      setAccount(data);
      setAccountError(null);
    }
  };

  const setFillField = (key) => (e) => setFill({ ...fill, [key]: e.target.value });
  const setParam = (key) => (e) => setParams({ ...params, [key]: e.target.value });

  const submitFill = async () => {
    const body = {
      side: fill.side,
      symbol: fill.symbol.trim(),
      shares: Number(fill.shares),
      price: Number(fill.price),
    };
    if (fill.date) body.date = fill.date;
    if (fill.fee) body.fee = Number(fill.fee);
    const data = await fillTask.run(() => post("/account/fill", body));
    if (data) setAccount(data.account);
  };

  const submitPlan = () =>
    planTask.run(() => {
      const weights = {};
      for (const line of params.weights.split("\n")) {
        const [name, value] = line.split("=");
        if (name?.trim() && value) weights[name.trim()] = Number(value);
      }
      const body = {
        weights,
        max_positions: Number(params.maxPositions),
        stop_loss: Number(params.stopLoss) / 100,
        take_profit: Number(params.takeProfit) / 100,
        neutralize: params.neutralize,
        quality_sell_pct: Number(params.sellWeak) > 0 ? Number(params.sellWeak) / 100 : null,
      };
      if (params.period.trim()) body.period = params.period.trim();
      return post("/account/plan", body);
    });

  const costValue = account
    ? toRecords(account.positions).reduce((sum, row) => sum + (row.cost_value ?? 0), 0)
    : 0;

  return (
    <section>
      {!account && (
        <>
          <h3>开户</h3>
          <div className="toolbar">
            <label>
              初始现金（元）
              <input value={cash} onChange={(e) => setCash(e.target.value)} />
            </label>
            <button onClick={init} disabled={initTask.loading}>开户</button>
            <span className="muted">台账保存在服务端 data/processed/ledger.json，不入版本库</span>
          </div>
          <Loading loading={initTask.loading} />
          <ErrorNote error={initTask.error || accountError} />
        </>
      )}
      {account && (
        <>
          <SummaryCards
            items={[
              ["可用现金", yuan(account.cash)],
              ["持仓数", String(account.positions.rows.length)],
              ["成本市值", yuan(costValue)],
            ]}
          />
          <h3>持仓（成本口径）</h3>
          <DataTable table={account.positions} />
          <h3>录入成交</h3>
          <div className="toolbar">
            <select value={fill.side} onChange={setFillField("side")}>
              <option value="buy">买入</option>
              <option value="sell">卖出</option>
            </select>
            <input placeholder="代码 600031" value={fill.symbol} onChange={setFillField("symbol")} />
            <input placeholder="股数（买入整手）" value={fill.shares} onChange={setFillField("shares")} />
            <input placeholder="价格" value={fill.price} onChange={setFillField("price")} />
            <input placeholder="日期（默认今天）" value={fill.date} onChange={setFillField("date")} />
            <input placeholder="费用（留空估算）" value={fill.fee} onChange={setFillField("fee")} />
            <button onClick={submitFill} disabled={fillTask.loading}>录入</button>
          </div>
          <Loading loading={fillTask.loading} />
          <ErrorNote error={fillTask.error} />
          {fillTask.data && (
            <p className="muted">
              已记录，现金余额 {yuan(fillTask.data.account.cash)}
              {fillTask.data.transaction.realized_pnl != null &&
                `，已实现净利 ${yuan(fillTask.data.transaction.realized_pnl)}`}
            </p>
          )}
          <h3>今日计划</h3>
          <p className="muted">
            从本地数据库读取全市场财务横截面与最新行情快照,按因子权重打分排名生成买卖建议;
            持仓评分落入后 N% 时提示卖出(填 0 关闭)。
          </p>
          <div className="toolbar">
            <label>
              报告期
              <input placeholder="默认最新" value={params.period} onChange={setParam("period")} />
            </label>
            <label>
              仓位数
              <input type="number" min="1" value={params.maxPositions} onChange={setParam("maxPositions")} />
            </label>
            <label>
              止损 %
              <input type="number" min="1" value={params.stopLoss} onChange={setParam("stopLoss")} />
            </label>
            <label>
              止盈 %
              <input type="number" min="1" value={params.takeProfit} onChange={setParam("takeProfit")} />
            </label>
            <label>
              偏弱卖出 %
              <input type="number" min="0" max="100" value={params.sellWeak} onChange={setParam("sellWeak")} />
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={params.neutralize}
                onChange={(e) => setParams({ ...params, neutralize: e.target.checked })}
              />
              行业中性化
            </label>
            <button onClick={submitPlan} disabled={planTask.loading}>生成今日计划</button>
          </div>
          <label className="block">
            因子权重（每行 因子=权重，负权重表示越小越好；可用：roe、revenue_yoy、net_profit_yoy、gross_margin、pe_dynamic、pb 等）
            <textarea rows={3} value={params.weights} onChange={setParam("weights")} />
          </label>
          <Loading loading={planTask.loading} />
          <ErrorNote error={planTask.error} />
          {planTask.data && (
            <>
              <SummaryCards
                items={[
                  ["计划日", planTask.data.plan_day],
                  ["报告期", planTask.data.period],
                  ["现金（前）", yuan(planTask.data.cash_before)],
                  ["现金（预估后）", yuan(planTask.data.cash_after_estimate)],
                  ["剩余槽位", String(planTask.data.slots)],
                ]}
              />
              <h3>卖出建议（止损/止盈/评分偏弱，受 T+1 约束）</h3>
              <DataTable table={toTable(planTask.data.sells)} />
              <h3>买入建议（整手、预算等额分配）</h3>
              <DataTable table={toTable(planTask.data.buys)} />
              <h3>策略评分前 {planTask.data.top_candidates.rows.length}（全市场 {planTask.data.universe} 只）</h3>
              <DataTable table={planTask.data.top_candidates} />
              <h3>持仓快照</h3>
              <DataTable table={planTask.data.snapshot} />
            </>
          )}
          <h3>成交流水</h3>
          <DataTable table={account.transactions} />
        </>
      )}
    </section>
  );
}
