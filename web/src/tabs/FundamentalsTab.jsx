import { useState } from "react";
import { get } from "../api.js";
import { useTask } from "../hooks.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading } from "../components/Feedback.jsx";

const desc = (table) => (table ? { ...table, rows: [...table.rows].reverse() } : null);

const yi = (value) => (value === null || value === undefined ? "–" : (value / 1e8).toFixed(2));
const AMOUNT_COLUMNS = {
  revenue: "营业收入(亿元)",
  net_profit: "净利润(亿元)",
  total_assets: "总资产(亿元)",
  total_equity: "净资产(亿元)",
  total_liabilities: "总负债(亿元)",
  revenue_single: "单季营收(亿元)",
  net_profit_single: "单季净利(亿元)",
  revenue_ttm: "营收TTM(亿元)",
  net_profit_ttm: "净利TTM(亿元)",
};
const FORMATTERS = Object.fromEntries(Object.keys(AMOUNT_COLUMNS).map((column) => [column, yi]));

export default function FundamentalsTab() {
  const [symbol, setSymbol] = useState("600031");
  const [yearly, setYearly] = useState(false);
  const [refresh, setRefresh] = useState(false);
  const ratios = useTask();
  const growth = useTask();
  const load = async () => {
    const query = `yearly=${yearly}&limit=0&refresh=${refresh}`;
    await ratios.run(() => get(`/fundamentals/${symbol}?${query}`));
    await growth.run(() => get(`/growth/${symbol}?limit=0&refresh=${refresh}`));
  };
  return (
    <section>
      <div className="toolbar">
        <label>代码<input value={symbol} onChange={(e) => setSymbol(e.target.value)} /></label>
        <label className="check">
          <input type="checkbox" checked={yearly} onChange={(e) => setYearly(e.target.checked)} />
          只要年报
        </label>
        <label className="check">
          <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} />
          强制刷新(从接口抓取)
        </label>
        <button onClick={load} disabled={ratios.loading || growth.loading}>计算指标与增速</button>
      </div>
      <p className="muted">
        默认读本地数据库,展示全部报告期,按报告期倒序,每页 20 条;
        库内无数据或勾选强制刷新时才联网抓取并入库。
      </p>
      <Loading loading={ratios.loading || growth.loading} />
      <ErrorNote error={ratios.error || growth.error} />
      <h3>基础财务比率</h3>
      <DataTable
        table={desc(ratios.data)}
        pageSize={20}
        headers={AMOUNT_COLUMNS}
        formatters={FORMATTERS}
      />
      <h3>单季 / TTM / 同比 / 环比</h3>
      <DataTable
        table={desc(growth.data)}
        pageSize={20}
        headers={AMOUNT_COLUMNS}
        formatters={FORMATTERS}
      />
    </section>
  );
}
