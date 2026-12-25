"""Тесты двуязычного словаря `opensc3/app/i18n.py` (RU/EN): без Qt, без устройства."""
from __future__ import annotations

import ast
import pathlib
import re
import string
import unittest
from unittest import mock

from opensc3.app import i18n

ROOT = pathlib.Path(__file__).resolve().parent.parent
I18N_PATH = ROOT / "opensc3" / "app" / "i18n.py"
NODE_NAME = re.compile(r"\b\d{1,2}:[A-Z][a-z]+ [A-Z]")


def _placeholders(text: str) -> list[str]:
    names: list[str] = []
    for _literal, field_name, _format_spec, _conversion in string.Formatter().parse(text):
        if field_name is not None:
            names.append(field_name)
    return sorted(names)


class DictionaryIntegrity(unittest.TestCase):
    def test_supported_langs_and_keys(self):
        self.assertEqual(i18n.SUPPORTED_LANGS, ("ru", "en"))
        keys = i18n.all_keys()
        self.assertIsInstance(keys, frozenset)
        self.assertGreater(len(keys), 100)
        self.assertEqual(keys, frozenset(i18n.STRINGS))

    def test_every_key_has_both_langs_non_empty(self):
        for key, entry in i18n.STRINGS.items():
            with self.subTest(key=key):
                self.assertIsInstance(entry, dict)
                for lang in i18n.SUPPORTED_LANGS:
                    self.assertIn(lang, entry, f"{key}: missing {lang}")
                    self.assertIsInstance(entry[lang], str)
                    self.assertTrue(entry[lang].strip(), f"{key}: empty {lang}")

    def test_placeholder_parity_ru_en(self):
        for key, entry in i18n.STRINGS.items():
            with self.subTest(key=key):
                ru_ph = _placeholders(entry["ru"])
                en_ph = _placeholders(entry["en"])
                self.assertEqual(ru_ph, en_ph, f"{key}: placeholders mismatch {ru_ph} != {en_ph}")

    def test_required_sections_covered(self):
        keys = i18n.all_keys()
        for prefix in ("header.", "link.", "tier.", "profile.", "mic.tab.", "eq.", "gate.", "drc.",
                       "voice.", "electric.", "routing.", "trim.", "settings.tab.", "tray.", "common."):
            self.assertTrue(any(k.startswith(prefix) for k in keys), f"missing prefix {prefix}")
        for key in (
            "mic.tab.pc", "mic.tab.monitor", "mic.tab.hw_input",
            "eq.field.enabled", "eq.field.type", "eq.field.freq", "eq.field.q", "eq.field.gain", "eq.clear",
            "electric.key.X", "electric.snap.n", "electric.snap.u", "electric.snap.l", "electric.accuracy",
            "routing.line_in_warning", "routing.double_processing_warning",
            "trim.dsp", "trim.ab", "trim.mix",
            "settings.tab.safety", "settings.tab.daemon", "settings.tab.obs",
            "settings.tab.pipewire", "settings.tab.ui",
            "common.apply", "common.cancel", "common.save", "common.delete", "common.clone",
            "common.import", "common.export", "common.close", "common.stop", "common.reset",
            "common.capture_factory",
        ):
            self.assertIn(key, keys)
        for code in "aAbBCdDeEFgGX":
            self.assertIn(f"electric.key.{code}", keys)

    def test_no_qt_import_and_no_node_names(self):
        source = I18N_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("PySide"), alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("PySide"), node.module)
        self.assertIsNone(NODE_NAME.search(source))


class Lookup(unittest.TestCase):
    def test_ru_and_en_lookup(self):
        self.assertEqual(i18n.tr("mic.tab.pc", "ru"), "Обработка (ПК)")
        self.assertEqual(i18n.tr("mic.tab.pc", "en"), "Processing (PC)")
        self.assertEqual(i18n.tr("trim.mix", "ru"), "Микс")
        self.assertEqual(i18n.tr("trim.mix", "en"), "Mix")

    def test_fallbacks(self):
        self.assertEqual(i18n.tr("mic.tab.pc", "de"), "Обработка (ПК)")
        self.assertEqual(i18n.tr("no.such.key", "en"), "no.such.key")
        self.assertEqual(i18n.tr("no.such.key", "ru"), "no.such.key")
        with mock.patch.dict(i18n.STRINGS, {"test.only_ru": {"ru": "только русский"}}):
            self.assertEqual(i18n.tr("test.only_ru", "en"), "только русский")

    def test_safe_formatting(self):
        self.assertEqual(i18n.tr("header.firmware", "en", fw="V22"), "Firmware V22")
        self.assertEqual(i18n.tr("header.firmware", "ru", fw="V22"), "Прошивка V22")
        # Недостающий или некорректный аргумент не роняет интерфейс.
        self.assertEqual(i18n.tr("header.firmware", "en"), "Firmware {fw}")
        self.assertEqual(i18n.tr("header.firmware", "en", wrong="x"), "Firmware {fw}")
        self.assertEqual(i18n.tr("common.ok", "en", extra=123), "OK")


if __name__ == "__main__":
    unittest.main()
