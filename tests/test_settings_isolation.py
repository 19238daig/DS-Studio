from src.config import Settings


def test_explicit_scratch_workspace_cannot_inherit_platform_or_live_embedding(tmp_path, monkeypatch):
    monkeypatch.setenv('WORKER_MODE','leased')
    settings=Settings(workspace=tmp_path)
    assert settings.platform_enabled is False
    assert settings.worker_mode=='single'
    assert settings.embedding_backend=='local'
    assert settings.api_key.get_secret_value()==''


def test_explicit_integration_settings_remain_available(tmp_path):
    settings=Settings(workspace=tmp_path,platform_enabled=True,embedding_backend='ollama')
    assert settings.platform_enabled is True
    assert settings.embedding_backend=='ollama'
