import json

from myai.engine import settings


def test_saved_settings_with_removed_image_description_keys_still_load(tmp_path, monkeypatch):
    # Profiles from before the image description was removed still hold these keys.
    saved = {
        'vision_model': 'old-vision-model',
        'vision_enabled': False,
        'vision_model_fallbacks': [{'endpoint_id': 'ep-1', 'model': 'old'}],
        'agent_email_confirm': False,
    }
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps(saved), encoding='utf-8')
    monkeypatch.setattr(settings, 'SETTINGS_FILE', str(path))
    settings._invalidate_caches()
    try:
        loaded = settings.load_settings()
        assert loaded['agent_email_confirm'] is False
        assert loaded['image_quality'] == settings.DEFAULT_SETTINGS['image_quality']
        assert not {'vision_model', 'vision_enabled', 'vision_model_fallbacks'} & set(settings.DEFAULT_SETTINGS)

        from myai.api.model_routes import _clear_endpoint_settings_for_endpoint

        _clear_endpoint_settings_for_endpoint(loaded, 'ep-1')
        settings.save_settings(loaded)
        assert json.loads(path.read_text(encoding='utf-8'))['agent_email_confirm'] is False
    finally:
        settings._invalidate_caches()
