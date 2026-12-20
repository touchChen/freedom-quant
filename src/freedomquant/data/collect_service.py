"""后台采集进程管理:CLI(`quant collect`)与 Web API 共用同一套逻辑.

只负责"进程生命周期"(启动/停止/状态/PID 文件),真正的采集循环仍在
`quant collect run`(cli.py)里。启动通过脱离终端的子进程运行 CLI,
因此 Web 触发的采集与命令行完全同源:同样的限速/轮询/断点续传。

约定:PID 文件放在数据库同目录,与库一一对应。日线写任务(collect/
catchup/verify)共用 collect.pid 互斥,避免互相把对方标记为中断;
分红采集写不同的表/任务集,用独立的 dividends.pid,可与日线采集并行,
但同类任务仍互斥。
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from freedomquant.data.store import Store

# tqdm 进度条(akshare 内部用它刷进度)写进日志后是 █ 方块 + 回车刷新,
# 纯文本展示即"乱码";显示前按特征剔除,只留有意义的日志行。
# 通用 ANSI CSI 转义(颜色 m / 光标上移 A / 擦除 K / 隐藏光标 ?25l 等)
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_TQDM_RE = re.compile(r"\d+%\|")


def _clean_log_tail(text: str, limit: int) -> list[str]:
    """去掉 tqdm 进度条 / 回车刷新 / ANSI 色码,返回最近 limit 行有效日志。"""
    text = _ANSI_RE.sub("", text)
    lines = []
    for raw in text.replace("\r", "\n").splitlines():
        line = raw.strip()
        if not line or _TQDM_RE.search(line):
            continue
        lines.append(line)
    return lines[-limit:]


def pidfile_path(db: Path, name: str = "collect.pid") -> Path:
    return db.parent / name


def pid_alive(pid: int) -> bool:
    """信号 0 只探测进程存在性,不产生实际影响。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running_pid(db: Path, name: str = "collect.pid") -> int | None:
    """返回存活采集进程的 PID;无 PID 文件或进程已死返回 None。"""
    pidfile = pidfile_path(db, name)
    if not pidfile.exists():
        return None
    try:
        pid = int(pidfile.read_text().strip())
    except ValueError:
        return None
    return pid if pid and pid_alive(pid) else None


@contextmanager
def process_guard(db: Path, *, pidfile_name: str = "collect.pid"):
    """写任务独占守卫:PID 文件 + SIGTERM→KeyboardInterrupt + 退出清理。

    collect run 与 ingest catchup 共用:已有存活写进程时拒绝启动,
    避免两个日线写任务互相把对方标记为中断;被 Web/CLI stop 发送
    SIGTERM 时转成 KeyboardInterrupt,走各命令自己的干净退出路径。
    PID 文件已被启动器预写为本进程 PID 时视为合法(后台启动路径)。
    分红采集传 pidfile_name="dividends.pid",与日线采集并行不互斥。
    """
    existing = running_pid(db, pidfile_name)
    if existing is not None and existing != os.getpid():
        raise RuntimeError(f"采集器已在运行(PID {existing}),先停止再启动")
    pidfile = pidfile_path(db, pidfile_name)
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text(str(os.getpid()))

    def _terminate(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, _terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
        if pidfile.exists() and pidfile.read_text().strip() == str(os.getpid()):
            pidfile.unlink()


def start(
    db: Path,
    *,
    interval: int = 1800,
    workers: int = 4,
    pause: float = 0.3,
    start: str = "19901219",
    once: bool = False,
    catchup_days: int | None = None,
    verify_sample: int | None = None,
    verify_repair: bool = False,
    dividends: bool = False,
    log_path: Path | None = None,
) -> int:
    """启动脱离终端的后台采集子进程,返回 PID;已在运行抛 RuntimeError。

    catchup_days 不为 None 时改跑 `quant ingest catchup --days N`
    (只补窗口内有缺口的股票),其余参数与常驻采集一致。
    verify_sample 不为 None 时改跑 `quant db verify --online --sample N`
    (N=0 即全市场逐股在线比对,verify_repair 同时修复缺口/差异),耗时较长。
    dividends=True 时改跑 `quant ingest dividends --all`(全市场分红送转
    事件,约 1 小时),日志默认 logs/collect_dividends.log。
    """
    guard_name = "dividends.pid" if dividends else "collect.pid"
    existing = running_pid(db, guard_name)
    if existing:
        raise RuntimeError(f"采集器已在运行(PID {existing}),先停止再启动")
    pidfile = pidfile_path(db, guard_name)
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.unlink(missing_ok=True)  # 清理残留
    default_log = "collect_dividends.log" if dividends else "collect.log"
    log_path = Path(log_path) if log_path else Path("logs") / default_log
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if dividends:
        command = [
            sys.executable,
            "-m",
            "freedomquant.cli",
            "ingest",
            "dividends",
            "--all",
            "--pause",
            str(pause),
            "--db",
            str(db),
        ]
    elif verify_sample is not None:
        command = [
            sys.executable,
            "-m",
            "freedomquant.cli",
            "db",
            "verify",
            "--online",
            "--sample",
            str(verify_sample),
            "--pause",
            str(pause),
            "--db",
            str(db),
        ]
        if verify_repair:
            command.append("--repair")
    elif catchup_days is not None:
        command = [
            sys.executable,
            "-m",
            "freedomquant.cli",
            "ingest",
            "catchup",
            "--days",
            str(catchup_days),
            "--workers",
            str(workers),
            "--pause",
            str(pause),
            "--db",
            str(db),
        ]
    else:
        command = [
            sys.executable,
            "-m",
            "freedomquant.cli",
            "collect",
            "run",
            "--interval",
            str(interval),
            "--workers",
            str(workers),
            "--pause",
            str(pause),
            "--start",
            start,
            "--db",
            str(db),
        ]
        if once:
            command.append("--once")
    with log_path.open("a", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            command,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            # 子进程起步即关掉 akshare 内部 tqdm 进度条,日志不再混入 █ 乱码
            env={**os.environ, "TQDM_DISABLE": "1"},
        )
    pidfile.write_text(str(process.pid))
    return process.pid


def _wait_exit(pid: int, timeout: float, *, poll: float = 0.5) -> bool:
    """轮询等待进程退出;在超时前退出返回 True,否则 False。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(poll)
    return not pid_alive(pid)


def _stop_one(db: Path, name: str, *, timeout: float, force: bool) -> dict | None:
    pid = running_pid(db, name)
    pidfile = pidfile_path(db, name)
    if not pid:
        pidfile.unlink(missing_ok=True)
        return None
    os.kill(pid, signal.SIGTERM)
    if _wait_exit(pid, timeout):
        pidfile.unlink(missing_ok=True)
        return {"stopped": True, "pid": pid}
    if not force:
        return {"stopped": False, "reason": "still_running", "pid": pid}
    os.kill(pid, signal.SIGKILL)
    _wait_exit(pid, 5.0, poll=0.2)
    pidfile.unlink(missing_ok=True)
    return {"stopped": True, "pid": pid, "forced": True}


def stop(db: Path, *, timeout: float = 10.0, force: bool = False) -> dict:
    """SIGTERM 干净停止后台任务(日线与分红各自独立,两个都在跑则一起停)。

    force 时超时再 SIGKILL。返回 {stopped, pid?, pids?, reason?, forced?};
    常驻循环已能在被中断时干净退出,正常情况下首个 SIGTERM 即生效,
    进度此前已落库。
    """
    results = []
    for name in ("collect.pid", "dividends.pid"):
        result = _stop_one(db, name, timeout=timeout, force=force)
        if result is not None:
            results.append(result)
    if not results:
        return {"stopped": False, "reason": "not_running"}
    if len(results) == 1:
        return results[0]
    combined: dict = {
        "stopped": all(item["stopped"] for item in results),
        "pid": results[0]["pid"],
        "pids": [item["pid"] for item in results],
    }
    if any(item.get("forced") for item in results):
        combined["forced"] = True
    if not combined["stopped"]:
        combined["reason"] = "still_running"
    return combined


def status(db: Path, *, log_path: Path | None = None, log_lines: int = 5) -> dict:
    """进程状态 + 最近日志 + 最新日线/分红任务进度(供 Web 轮询)。

    日线与分红可同时运行(各自 PID 文件);mode 在有分红进程时为
    dividends,日志取 collect_dividends.log(不存在则回退 collect.log)。
    """
    collect_pid = running_pid(db)
    dividends_pid = running_pid(db, "dividends.pid")
    pid = collect_pid or dividends_pid
    job = None
    dividends_job = None
    if db.exists():
        with Store(db) as store:
            jobs, _ = store.read_table("ingestion_jobs", limit=50)
        if not jobs.empty:
            daily = jobs[jobs["dataset"] == "daily"]
            if not daily.empty:
                row = daily.iloc[0]
                job = {
                    "job_id": int(row["job_id"]),
                    "status": row["status"],
                    "success": int(row["success_count"]),
                    "failed": int(row["failed_count"]),
                    "total": int(row["total_count"]),
                }
            div = jobs[jobs["dataset"] == "dividends"]
            if not div.empty:
                row = div.iloc[0]
                dividends_job = {
                    "job_id": int(row["job_id"]),
                    "status": row["status"],
                    "success": int(row["success_count"]),
                    "failed": int(row["failed_count"]),
                    "total": int(row["total_count"]),
                }
    mode = "dividends" if dividends_pid else "collect"
    if log_path is None:
        preferred = Path("logs") / (
            "collect_dividends.log" if mode == "dividends" else "collect.log"
        )
        log_path = preferred if preferred.exists() else Path("logs") / "collect.log"
    tail: list[str] = []
    if log_path.exists():
        tail = _clean_log_tail(log_path.read_text(encoding="utf-8", errors="replace"), log_lines)
    return {
        "running": pid is not None,
        "pid": pid,
        "collect_pid": collect_pid,
        "dividends_pid": dividends_pid,
        "mode": mode,
        "log_tail": tail,
        "daily_job": job,
        "dividends_job": dividends_job,
    }
