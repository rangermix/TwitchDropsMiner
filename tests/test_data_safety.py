"""Accept valid settings and preserve the last saved file on read or write failure."""

import json
from unittest.mock import patch

import pytest

from src.config.settings import Settings, default_settings
from src.utils import json_load, json_save


def test_json_load_rejects_a_non_object(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError):
        json_load(path, {})


@pytest.mark.parametrize("content", ["{trunc", "[]", b"\xff\xfe", '{"proxy": {"__type": "URL"}}'])
def test_damaged_settings_are_not_overwritten_or_reset(tmp_path, content):
    path = tmp_path / "settings.json"
    original = content if isinstance(content, bytes) else content.encode()
    path.write_bytes(original)
    with patch("src.config.settings.SETTINGS_PATH", path), pytest.raises(ValueError) as exc:
        Settings()
    assert str(exc.value).startswith("Cannot read settings.json.")
    assert exc.value.__suppress_context__
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_settings_utf8_bom_keeps_proxy_and_claim_preferences(tmp_path):
    path = tmp_path / "settings.json"
    data = {"proxy": "http://proxy.invalid:8080", "auto_claim": {"enabled": False}}
    path.write_text(json.dumps(data), encoding="utf-8-sig")
    with patch("src.config.settings.SETTINGS_PATH", path):
        settings = Settings()
        assert settings.proxy == data["proxy"]
        assert settings.auto_claim["enabled"] is False
        settings.save()
        assert Settings().auto_claim["enabled"] is False
    assert json.loads(path.read_text(encoding="utf-8"))["proxy"] == data["proxy"]


def test_missing_settings_still_use_defaults(tmp_path):
    with patch("src.config.settings.SETTINGS_PATH", tmp_path / "settings.json"):
        assert Settings().auto_claim == default_settings["auto_claim"]


def test_settings_io_error_does_not_reset_preferences(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{}", encoding="utf-8")
    with (
        patch("src.config.settings.SETTINGS_PATH", path),
        patch("src.utils.json_utils.open", side_effect=PermissionError),
        pytest.raises(PermissionError),
    ):
        Settings()


def test_unknown_file_status_does_not_select_defaults(tmp_path):
    path = tmp_path / "settings.json"
    with patch.object(type(path), "lstat", side_effect=PermissionError), pytest.raises(PermissionError):
        json_load(path, {})


def test_dangling_link_does_not_select_defaults(tmp_path):
    path = tmp_path / "settings.json"
    try:
        path.symlink_to(tmp_path / "missing.json")
    except OSError:
        pytest.skip("OS does not allow symlink creation")
    with pytest.raises(FileNotFoundError):
        json_load(path, {})
    assert path.is_symlink()


def test_fsync_failure_preserves_previous_settings(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{}", encoding="utf-8")
    with patch("src.utils.json_utils.os.fsync", side_effect=OSError), pytest.raises(OSError):
        json_save(path, {"language": "English"})
    assert path.read_bytes() == b"{}"
    assert list(tmp_path.iterdir()) == [path]
