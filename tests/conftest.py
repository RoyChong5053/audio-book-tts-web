"""共享 fixture：把数据目录隔离到 tmp。"""

import os

import pytest


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("AUDIOBOOK_DATA", str(d))
    return str(d)


@pytest.fixture()
def store(data_dir):
    from app.store import BookStore

    return BookStore()


@pytest.fixture()
def settings(data_dir):
    from app.settings import SettingsStore

    return SettingsStore()


@pytest.fixture()
def audio(data_dir):
    import os

    from app.audio_store import BookAudioStore

    return BookAudioStore(os.path.join(data_dir, "audio"))