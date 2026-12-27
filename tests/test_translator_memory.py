"""Only the active language stays in memory; the list and switching behave as before."""

import json
import logging

import pytest

from src.config import DEFAULT_LANG, LANG_PATH
from src.i18n import translator as translator_module
from src.i18n.translator import Translator


def test_every_language_can_be_listed_and_selected():
    expected = {}
    for path in LANG_PATH.glob("*.json"):
        content = json.loads(path.read_text(encoding="utf-8"))
        expected[content["language_name"]] = content
    translator = Translator()

    assert translator.get_languages() == sorted(expected)
    assert (translator.current_language, translator.t) == (DEFAULT_LANG, expected[DEFAULT_LANG])
    for language in expected:
        translator.set_language(language)
        assert (translator.current_language, translator.t) == (language, expected[language])


def test_inactive_languages_are_not_kept():
    translator = Translator()
    translator.set_language("Deutsch")
    held = [value for value in vars(translator).values() if isinstance(value, dict)]
    assert sum(len(json.dumps(value, default=str)) for value in held) < 2 * len(json.dumps(translator.t))


def test_unusable_files_are_skipped_with_a_warning(tmp_path, monkeypatch, caplog):
    english = (LANG_PATH / "English.json").read_text(encoding="utf-8")
    (tmp_path / "any-name.json").write_text(english, encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "nameless.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(translator_module, "LANG_PATH", tmp_path)
    caplog.set_level(logging.WARNING)
    translator = Translator()

    assert translator.get_languages() == [DEFAULT_LANG]
    assert sorted(name for name in ("broken.json", "nameless.json") if name in caplog.text) == [
        "broken.json", "nameless.json"]
    with pytest.raises(ValueError, match="Unrecognized language"):
        translator.set_language("broken")
    assert (translator.current_language, translator.t) == (DEFAULT_LANG, json.loads(english))
