"""テスト全体の設定: 音源分離（Demucs）は重いので、テストでは使わない"""
import os

os.environ["AUTODJ_STEMS"] = "0"

import pytest


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    """本物の data/settings.json を読まない（既定 = リンクからの追加は無効・シートなし）"""
    from backend import settings
    monkeypatch.setattr(settings, "PATH", tmp_path / "settings.json")
    monkeypatch.delenv("AUTODJ_LINK_IMPORT", raising=False)


@pytest.fixture(autouse=True)
def _own_contribute(tmp_path, monkeypatch):
    """本物の同意・送信待ち・集めたデータを読まない（送り先なし = 何も送らない）"""
    from backend import collected, contribute
    monkeypatch.setattr(contribute, "STATE", tmp_path / "contribute.json")
    monkeypatch.setattr(contribute, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(contribute, "ENDPOINT_FILE", tmp_path / "endpoint.txt")
    monkeypatch.delenv("AUTODJ_CONTRIBUTE_URL", raising=False)
    monkeypatch.setattr(collected, "ITEMS", tmp_path / "collected" / "items")
    monkeypatch.setattr(collected, "ADMIN", tmp_path / "contribute_admin.json")


@pytest.fixture
def link_on(monkeypatch):
    """リンクからの追加を有効にする"""
    monkeypatch.setenv("AUTODJ_LINK_IMPORT", "1")
