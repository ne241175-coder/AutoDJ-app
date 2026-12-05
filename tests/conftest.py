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


@pytest.fixture
def link_on(monkeypatch):
    """リンクからの追加を有効にする"""
    monkeypatch.setenv("AUTODJ_LINK_IMPORT", "1")
