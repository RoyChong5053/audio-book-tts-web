"""3.7：api_key 明文不再回传（公开 JSON），且更新时留空/缺失不清空 key。"""

import pytest


@pytest.fixture()
def settings(data_dir):
    from app.settings import SettingsStore

    return SettingsStore()


def test_to_public_json_hides_api_key(settings):
    s = settings.get()
    s.tts.api_key = "sk-secret"
    settings.save(s)
    pub = settings.get().to_public_json()
    assert "api_key" not in pub["tts"]
    assert pub["tts"]["hasKey"] is True
    assert "key" not in pub["profiles"][0]
    assert "hasKey" in pub["profiles"][0]


def test_update_preserves_api_key(settings):
    s = settings.get()
    s.tts.api_key = "sk-secret"
    settings.save(s)
    # 只改其它字段
    s2 = settings.update({"tts": {"model": "m2"}})
    assert s2.tts.api_key == "sk-secret"
    assert s2.tts.model == "m2"
    # api_key 为空串也不清
    s3 = settings.update({"tts": {"api_key": "", "model": "m3"}})
    assert s3.tts.api_key == "sk-secret"
    assert s3.tts.model == "m3"
    pub = settings.get().to_public_json()
    assert pub["tts"]["hasKey"] is True


def test_tts_profile_to_public_json(settings):
    s = settings.get()
    s.profiles.append(s.profiles[0])
    s.profiles[-1].api_key = "sk-p"
    settings.save(s)
    pub = settings.get().to_public_json()
    for p in pub["profiles"]:
        assert "key" not in p
        assert "hasKey" in p
