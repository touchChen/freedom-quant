import { useEffect, useState } from "react";
import { get } from "../api.js";
import DataTable from "../components/DataTable.jsx";
import { ErrorNote, Loading } from "../components/Feedback.jsx";

const PAGE_SIZES = [100, 200, 500];

const HEADERS = {
  symbol: "代码",
  name: "名称",
  industry: "行业",
  close: "现价",
  total_mv: "总市值",
  quote_date: "行情日期",
};

const FORMATTERS = {
  close: (value) => (value == null ? "–" : Number(value).toFixed(2)),
  // total_mv 单位为元,折算为亿
  total_mv: (value) => (value == null ? "–" : `${(Number(value) / 1e8).toFixed(1)} 亿`),
};

export default function StocksTab() {
  const [refresh, setRefresh] = useState(false);
  const [query, setQuery] = useState(""); // 输入框内容
  const [search, setSearch] = useState(""); // 已提交的查询词
  const [pageSize, setPageSize] = useState(100);
  const [offset, setOffset] = useState(0);
  const [nonce, setNonce] = useState(0); // 手动刷新计数
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const params = new URLSearchParams({ offset: String(offset), limit: String(pageSize) });
    if (search) params.set("q", search);
    if (refresh) params.set("refresh", "true");
    get(`/stocks?${params.toString()}`)
      .then((result) => {
        if (!cancelled) {
          setData(result);
          setError(null);
        }
      })
      .catch((e) => !cancelled && setError(e.message))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
    // refresh 不入依赖:勾选只影响下一次点击/翻页,避免来回切换重复抓接口
  }, [search, offset, pageSize, nonce]);

  const total = data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.floor(offset / pageSize) + 1;
  const goto = (nextOffset) => setOffset(Math.max(0, Math.min(nextOffset, (pages - 1) * pageSize)));
  const applySearch = (event) => {
    event.preventDefault();
    setOffset(0);
    setSearch(query.trim());
    setNonce((n) => n + 1);
  };

  return (
    <section>
      <div className="toolbar">
        <form onSubmit={applySearch} className="inline-form">
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="代码、名称或行业,如 600 / 茅台 / 半导体"
            aria-label="查询股票"
          />
          <button type="submit">查询</button>
          {search && (
            <button
              type="button"
              onClick={() => {
                setQuery("");
                setSearch("");
                setOffset(0);
              }}
            >
              清除
            </button>
          )}
        </form>
        <label className="check">
          每页
          <select value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setOffset(0); }}>
            {PAGE_SIZES.map((size) => (
              <option key={size} value={size}>{size}</option>
            ))}
          </select>
        </label>
        <label className="check">
          <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} />
          强制刷新(从接口抓取)
        </label>
        <button onClick={() => setNonce((n) => n + 1)} disabled={loading}>刷新</button>
      </div>
      <div className="toolbar">
        {data && (
          <span className="muted">
            {search ? `匹配 ${total} / ${data.universe} 只` : `全市场 ${total} 只`}
            第 {page} / {pages} 页
          </span>
        )}
        <span className="pager">
          <button onClick={() => goto(0)} disabled={loading || offset === 0}>首页</button>
          <button onClick={() => goto(offset - pageSize)} disabled={loading || offset === 0}>上一页</button>
          <button
            onClick={() => goto(offset + pageSize)}
            disabled={loading || !data || page >= pages}
          >
            下一页
          </button>
          <button onClick={() => goto((pages - 1) * pageSize)} disabled={loading || page >= pages}>
            末页
          </button>
        </span>
      </div>
      <Loading loading={loading} />
      <ErrorNote error={error} />
      <DataTable table={data} maxRows={null} className="fit" headers={HEADERS} formatters={FORMATTERS} />
      <p className="muted">
        现价与总市值取库内最近数据:优先收盘快照,缺失时回退各自最新不复权日线收盘;未采集到行情时显示 –。
      </p>
    </section>
  );
}
