import { useEffect, useState } from "react";

function format(value) {
  if (value === null || value === undefined) return "–";
  if (typeof value === "number") {
    return Number.isInteger(value) ? String(value) : value.toFixed(4).replace(/\.?0+$/, "");
  }
  return String(value);
}

export default function DataTable({ table, maxRows = 100, pageSize, className, headers, formatters }) {
  const [page, setPage] = useState(0);
  useEffect(() => {
    setPage(0);
  }, [table]);
  if (!table || !table.rows.length) return <p className="muted">暂无数据</p>;
  const pages = pageSize ? Math.max(1, Math.ceil(table.rows.length / pageSize)) : 1;
  const current = Math.min(page, pages - 1);
  const rows = pageSize
    ? table.rows.slice(current * pageSize, current * pageSize + pageSize)
    : maxRows
      ? table.rows.slice(0, maxRows)
      : table.rows;
  return (
    <div className="table-wrap">
      <table className={className}>
        <thead>
          <tr>
            {table.columns.map((column) => (
              <th key={column}>{(headers && headers[column]) || column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr key={rowIndex}>
              {row.map((value, cellIndex) => {
                const column = table.columns[cellIndex];
                const render = (formatters && formatters[column]) || format;
                return <td key={cellIndex}>{render(value)}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {pageSize && pages > 1 && (
        <div className="pager">
          <button onClick={() => setPage(current - 1)} disabled={current === 0}>上一页</button>
          <span className="muted">第 {current + 1} / {pages} 页 · 共 {table.rows.length} 行</span>
          <button onClick={() => setPage(current + 1)} disabled={current >= pages - 1}>下一页</button>
        </div>
      )}
      {!pageSize && maxRows && table.rows.length > maxRows && (
        <p className="muted">仅显示前 {maxRows} 行，共 {table.rows.length} 行</p>
      )}
    </div>
  );
}
