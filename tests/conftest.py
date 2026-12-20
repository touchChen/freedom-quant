"""全局测试隔离:读路径默认库逐用例指向临时文件,绝不触碰真实数据库。"""

import pytest


@pytest.fixture(autouse=True)
def _isolated_default_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEDOMQUANT_DB", str(tmp_path / "default.db"))
