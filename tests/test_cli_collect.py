"""quant collect 命令组测试:mock 数据源/进程操作,不触网不起真进程。"""

import os
import re
import signal

import pandas as pd
import pytest
from typer.testing import CliRunner

from freedomquant.cli import app
from freedomquant.data.akshare_provider import AkShareProvider
from freedomquant.data.store import Store

runner = CliRunner()


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    os.environ["COLUMNS"] = "200"


@pytest.fixture()
def db(tmp_path):
    return tmp_path / "processed" / "test.db"


@pytest.fixture(autouse=True)
def mock_provider(monkeypatch):
    monkeypatch.setattr(
        AkShareProvider,
        "stock_list",
        lambda self: pd.DataFrame(
            {"symbol": ["600031", "000001"], "name": ["三一重工", "平安银行"]}
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "trading_calendar",
        lambda self: pd.DataFrame(
            {
                "date": pd.date_range("2026-12-01", "2026-12-11").strftime("%Y-%m-%d"),
                "is_trading_day": 1,
            }
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "market_snapshot",
        lambda self: pd.DataFrame(
            {"symbol": ["600031"], "name": ["三一重工"], "close": [10.0], "pb": [1.2]}
        ),
    )
    monkeypatch.setattr(
        AkShareProvider,
        "daily_history",
        lambda self, symbol, start, end, *, adjust="qfq", sources=None: pd.DataFrame(
            {
                "date": pd.date_range(f"{start[:4]}-{start[4:6]}-{start[6:]}", periods=3).strftime(
                    "%Y-%m-%d"
                ),
                "close": [10.0, 10.1, 10.2],
                "volume": [1000] * 3,
            }
        ),
    )


def test_collect_run_once(db):
    result = runner.invoke(
        app,
        ["collect", "run", "--once", "--workers", "2", "--pause", "0", "--db", str(db)],
    )
    assert result.exit_code == 0, result.output
    output = strip_ansi(result.output)
    assert "日线增量" in output
    assert "快照" in output
    with Store(db) as store:
        assert store.universe_asof(pd.Timestamp.now().strftime("%Y-%m-%d")) == [
            "000001",
            "600031",
        ]
        assert len(store.prices(adjust="raw")) == 6
        assert len(store.prices(adjust="hfq")) == 6
    assert not (db.parent / "collect.pid").exists()  # 退出时清理自己的 PID 文件


def test_collect_status_not_running(db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["collect", "status", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "未在运行" in strip_ansi(result.output)


def test_collect_start_spawns_detached_process(db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 424242
            spawned.append((command, kwargs))

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    result = runner.invoke(app, ["collect", "start", "--workers", "3", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "424242" in strip_ansi(result.output)
    command, kwargs = spawned[0]
    assert command[1:4] == ["-m", "freedomquant.cli", "collect"]
    assert "run" in command and "--workers" in command and "3" in command
    assert kwargs["start_new_session"] is True
    assert kwargs["env"]["TQDM_DISABLE"] == "1"  # 子进程起步即关 tqdm 进度条
    assert (db.parent / "collect.pid").read_text() == "424242"
    assert (tmp_path / "logs" / "collect.log").exists()

    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", lambda pid, sig: None)
    again = runner.invoke(app, ["collect", "start", "--db", str(db)])
    assert again.exit_code != 0
    assert "已在运行" in strip_ansi(again.output)


def test_collect_stop_sends_sigterm(db, monkeypatch):
    pidfile = db.parent / "collect.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text(str(os.getpid()))
    sent = []

    def fake_kill(pid, sig):
        sent.append((pid, sig))
        if sig == 0 and any(previous == signal.SIGTERM for _, previous in sent):
            raise ProcessLookupError  # SIGTERM 后进程已退出

    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", fake_kill)
    result = runner.invoke(app, ["collect", "stop", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert (os.getpid(), signal.SIGTERM) in sent  # 首个调用是信号 0 存活探测
    assert "已停止" in strip_ansi(result.output)
    assert not pidfile.exists()


def test_collect_stop_without_pidfile(db):
    result = runner.invoke(app, ["collect", "stop", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "未在运行" in strip_ansi(result.output)


def test_status_log_tail_strips_tqdm(tmp_path):
    from freedomquant.data import collect_service

    log = tmp_path / "collect.log"
    log.write_text(
        "股票列表已更新\r\n"
        "\r  0%|          | 0/1 [00:00<?, ?it/s]\r100%|██████████| 1/1 [00:00<00:00,  4.11it/s]\r\n"
        "                                             \r\n"
        "\x1b[A\x1b[A\x1b[1;33m提示\x1b[0m\r\n"
        "日线增量：2/2 只成功,写入 6 行\r\n",
        encoding="utf-8",
    )
    info = collect_service.status(tmp_path / "none.db", log_path=log, log_lines=5)
    assert info["log_tail"] == ["股票列表已更新", "提示", "日线增量：2/2 只成功,写入 6 行"]


def test_collect_run_accepts_prewritten_own_pid(db):
    """后台启动器(collect_service.start)会预写子进程 PID,守卫须放行自己。"""
    pidfile = db.parent / "collect.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text(str(os.getpid()))
    result = runner.invoke(
        app,
        ["collect", "run", "--once", "--workers", "2", "--pause", "0", "--db", str(db)],
    )
    assert result.exit_code == 0, result.output
    assert not pidfile.exists()


def test_collect_run_exits_when_daily_interrupted(db, monkeypatch):
    """SIGTERM 在日线阶段被 collect_daily 吞掉后,常驻循环须据此干净退出而非继续休眠。"""

    def fake_collect_daily(*args, **kwargs):
        return {
            "symbols": 2,
            "rows": 0,
            "succeeded": [],
            "failed": [],
            "end": "2026-12-15",
            "job_id": 1,
            "interrupted": True,
        }

    def no_sleep(seconds):
        raise AssertionError("日线被中断后不应进入轮询休眠")

    monkeypatch.setattr("freedomquant.cli.collect_ops.collect_daily", fake_collect_daily)
    monkeypatch.setattr("freedomquant.cli.time.sleep", no_sleep)
    result = runner.invoke(
        app,
        ["collect", "run", "--workers", "2", "--pause", "0", "--db", str(db)],
    )
    assert result.exit_code == 0, result.output
    output = strip_ansi(result.output)
    assert "采集器已退出" in output
    assert "本轮完成" not in output
    assert not (db.parent / "collect.pid").exists()


def test_collect_stop_force_kills_stuck_process(db, monkeypatch):
    """SIGTERM 超时仍未退出(在途请求卡住),--force 须 SIGKILL 兜底并清理 PID。"""
    pidfile = db.parent / "collect.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text(str(os.getpid()))
    sent = []

    def fake_kill(pid, sig):
        sent.append((pid, sig))
        if sig == 0 and any(previous == signal.SIGKILL for _, previous in sent):
            raise ProcessLookupError  # SIGKILL 后进程才退出

    clock = {"now": 0.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", fake_kill)
    monkeypatch.setattr("freedomquant.data.collect_service.time.sleep", fake_sleep)
    monkeypatch.setattr("freedomquant.data.collect_service.time.monotonic", lambda: clock["now"])
    result = runner.invoke(app, ["collect", "stop", "--force", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert (os.getpid(), signal.SIGKILL) in sent
    assert "已停止" in strip_ansi(result.output)
    assert not pidfile.exists()


def test_collect_stop_still_running_without_force(db, monkeypatch):
    """未加 --force 时超时只提示,不 SIGKILL,保留 PID 文件。"""
    pidfile = db.parent / "collect.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text(str(os.getpid()))
    sent = []

    def fake_kill(pid, sig):
        sent.append((pid, sig))  # 进程始终存活,信号 0 不抛

    clock = {"now": 0.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr("freedomquant.data.collect_service.os.kill", fake_kill)
    monkeypatch.setattr("freedomquant.data.collect_service.time.sleep", fake_sleep)
    monkeypatch.setattr("freedomquant.data.collect_service.time.monotonic", lambda: clock["now"])
    result = runner.invoke(app, ["collect", "stop", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert (os.getpid(), signal.SIGTERM) in sent
    assert not any(sig == signal.SIGKILL for _, sig in sent)
    output = strip_ansi(result.output)
    assert "尚未退出" in output
    assert "--force" in output
    assert pidfile.exists()


def test_start_verify_mode_spawns_db_verify(db, tmp_path, monkeypatch):
    from freedomquant.data import collect_service

    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 626262
            spawned.append(command)

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    pid = collect_service.start(db, verify_sample=0, verify_repair=False)
    assert pid == 626262
    command = spawned[0]
    assert command[1:5] == ["-m", "freedomquant.cli", "db", "verify"]
    assert "--online" in command and "--sample" in command and "0" in command
    assert "--repair" not in command


def test_start_dividends_mode_spawns_ingest_dividends(db, tmp_path, monkeypatch):
    from freedomquant.data import collect_service

    monkeypatch.chdir(tmp_path)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 737373
            spawned.append(command)

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    pid = collect_service.start(db, dividends=True, pause=0.5)
    assert pid == 737373
    command = spawned[0]
    assert command[1:5] == ["-m", "freedomquant.cli", "ingest", "dividends"]
    assert "--all" in command and "--pause" in command and "0.5" in command
    assert (tmp_path / "logs" / "collect_dividends.log").exists()
    assert (db.parent / "dividends.pid").read_text() == "737373"
    assert not (db.parent / "collect.pid").exists()  # 不占日线守卫


def test_status_reports_dividends_mode_and_job(db, tmp_path, monkeypatch):
    from freedomquant.data import collect_service

    monkeypatch.chdir(tmp_path)
    with Store(db) as store:
        job_id = store.start_job("dividends", total_count=100)
        store.update_job_progress(job_id, 40, 2)
    pidfile = db.parent / "dividends.pid"
    pidfile.write_text("848484")
    monkeypatch.setattr(collect_service, "pid_alive", lambda pid: True)
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "logs" / "collect_dividends.log").write_text("分红入库进行中\n", encoding="utf-8")
    info = collect_service.status(db)
    assert info["running"] is True
    assert info["mode"] == "dividends"
    assert info["dividends_job"]["success"] == 40
    assert info["dividends_job"]["total"] == 100
    assert info["log_tail"] == ["分红入库进行中"]
    # 进程不在 → 回到 collect 模式,不再尾随分红日志
    monkeypatch.setattr(collect_service, "pid_alive", lambda pid: False)
    assert collect_service.status(db)["mode"] == "collect"


def test_ingest_dividends_refuses_when_collector_running(db, monkeypatch):
    from freedomquant.data import collect_service

    pidfile = db.parent / "dividends.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.write_text("959595")
    monkeypatch.setattr(collect_service, "pid_alive", lambda pid: True)
    result = runner.invoke(
        app, ["ingest", "dividends", "-s", "600031", "--db", str(db)]
    )
    assert result.exit_code != 0
    assert "已在运行" in strip_ansi(result.output)


def test_dividends_runs_alongside_daily_collector(db, monkeypatch):
    """日线采集占 collect.pid 时,分红采集(独立守卫)仍可启动。"""
    from freedomquant.data import collect_service

    daily_pid = db.parent / "collect.pid"
    daily_pid.parent.mkdir(parents=True, exist_ok=True)
    daily_pid.write_text("111111")
    monkeypatch.setattr(collect_service, "pid_alive", lambda pid: True)
    spawned = []

    class FakePopen:
        def __init__(self, command, **kwargs):
            self.pid = 222222
            spawned.append(command)

    monkeypatch.setattr("freedomquant.data.collect_service.subprocess.Popen", FakePopen)
    assert collect_service.start(db, dividends=True) == 222222
    assert "dividends" in spawned[0]
    # 两个都在跑 → stop 一起停
    monkeypatch.setattr(collect_service.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(collect_service, "_wait_exit", lambda pid, timeout, poll=0.5: True)
    result = collect_service.stop(db)
    assert result["stopped"] is True
    assert set(result["pids"]) == {111111, 222222}
