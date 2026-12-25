"""Тесты конфигурации OpenSC3 (opensc3/config.py)."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from opensc3 import config as C


class Paths(unittest.TestCase):
    def test_xdg_config_home_absolute_and_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            abs_dir = os.path.join(tmp, "cfg")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": abs_dir}):
                self.assertEqual(C.default_config_path(), Path(abs_dir) / "opensc3" / "config.toml")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "relative/cfg"}):
                self.assertEqual(C.default_config_path(), Path.home() / ".config" / "opensc3" / "config.toml")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}):
                self.assertEqual(C.default_config_path(), Path.home() / ".config" / "opensc3" / "config.toml")
            with mock.patch.object(os.environ, "get", return_value="/tmp/bad\x00path"):
                self.assertEqual(C.default_config_path(), Path.home() / ".config" / "opensc3" / "config.toml")


class DefaultsAndRoundtrip(unittest.TestCase):
    def test_defaults_safe_write_tier_off(self):
        cfg = C.Config()
        self.assertEqual(cfg.schema_version, 1)
        self.assertEqual(cfg.safety.write_tier, "off")
        self.assertEqual(cfg.safety.cpu_ceiling_pct, 92)
        self.assertEqual(cfg.safety.ram_ceiling_pct, 88)
        self.assertEqual(cfg.safety.apply_mode, "auto_debounced")
        self.assertEqual(cfg.polling.interval_ms, 500)
        self.assertEqual(cfg.polling.background_mode, "off")
        self.assertEqual(cfg.profiles.active, "")
        self.assertTrue(cfg.profiles.auto_apply_on_hotplug)
        self.assertEqual(cfg.profiles.hotplug_settle_ms, 1500)
        self.assertEqual(cfg.profiles.on_button_overwrite, "notify")
        self.assertEqual(cfg.profiles.ab_slot_b, "factory")
        self.assertTrue(cfg.obs.enabled)
        self.assertFalse(cfg.obs.overlay_ws_enabled)
        self.assertEqual(cfg.obs.overlay_ws_port, 4466)
        self.assertEqual(cfg.pipewire.companion_filter_node, "")
        self.assertTrue(cfg.pipewire.warn_double_processing)
        self.assertEqual(cfg.ui.language, "ru")
        self.assertTrue(cfg.ui.close_to_tray)

    def test_save_load_roundtrip_permissions_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "opensc3"
            path = cfg_dir / "config.toml"
            cfg1 = C.update_config(
                C.Config(),
                {
                    "safety.write_tier": "dsp_safe",
                    "polling.interval_ms": 750,
                    "profiles.active": "my-voice_1",
                    "obs": {"overlay_ws_enabled": True, "overlay_ws_port": 4500},
                    "pipewire": {"companion_filter_node": 'effect "a\\b" 1'},
                    "ui": {"language": "en", "close_to_tray": False},
                },
            )
            saved = C.save_config(cfg1, path)
            self.assertEqual(saved, path)
            self.assertEqual(stat.S_IMODE(cfg_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            toml_text = path.read_text(encoding="utf-8")
            self.assertEqual(toml_text, C.to_toml(cfg1))
            parsed = tomllib.loads(toml_text)
            self.assertEqual(parsed["pipewire"]["companion_filter_node"], 'effect "a\\b" 1')
            escaped_sample = 'a\tb\nc"\\d\x01'
            self.assertEqual(tomllib.loads(f"v = {C._toml_string(escaped_sample)}")["v"], escaped_sample)

            loaded = C.load_config(path)
            self.assertEqual(loaded, cfg1)
            self.assertEqual(json.loads(json.dumps(C.to_dict(loaded))), C.to_dict(loaded))

            cfg2 = C.update_config(cfg1, {"safety.write_tier": "off"})
            C.save_config(cfg2, path)
            bak = path.with_name("config.toml.bak")
            self.assertTrue(bak.exists())
            self.assertEqual(stat.S_IMODE(bak.stat().st_mode), 0o600)
            self.assertEqual(bak.read_text(encoding="utf-8"), toml_text)
            self.assertEqual(C.load_config(path), cfg2)

    def test_missing_and_corrupt_files_fall_back_to_safe_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.toml"
            self.assertEqual(C.load_config(missing), C.Config())

            corrupt = Path(tmp) / "corrupt.toml"
            corrupt.write_text("[safety\nwrite_tier = 'dsp_full'", encoding="utf-8")
            self.assertEqual(C.load_config(corrupt).safety.write_tier, "off")

            bad_utf8 = Path(tmp) / "bad_utf8.toml"
            bad_utf8.write_bytes(b"\xff\xfe\xfd")
            self.assertEqual(C.load_config(bad_utf8).safety.write_tier, "off")

            huge = Path(tmp) / "huge.toml"
            huge.write_text("a = " + ('"x"' * 1), encoding="utf-8")
            with mock.patch.object(C, "MAX_CONFIG_BYTES", 8):
                huge.write_text('schema_version = 1\n[safety]\nwrite_tier = "dsp_full"\n', encoding="utf-8")
                self.assertEqual(C.load_config(huge).safety.write_tier, "off")

    def test_symlink_refused_on_load_save_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real.toml"
            real.write_text(C.to_toml(C.update_config(C.Config(), {"safety.write_tier": "dsp_full"})), encoding="utf-8")
            link = Path(tmp) / "link.toml"
            link.symlink_to(real)
            legacy = Path(tmp) / "opensc3.conf"
            legacy.write_text("[write]\nenabled=true\n", encoding="utf-8")

            self.assertEqual(C.load_config(link, legacy_conf=legacy).safety.write_tier, "off")
            with self.assertRaises(OSError):
                C.save_config(C.Config(), link)

            target = Path(tmp) / "cfg.toml"
            C.save_config(C.Config(), target)
            bak_link = Path(tmp) / "cfg.toml.bak"
            bak_link.symlink_to(real)
            with self.assertRaises(OSError):
                C.save_config(C.Config(), target)


class LegacyMigration(unittest.TestCase):
    def test_migrates_legacy_when_config_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            legacy = Path(tmp) / "opensc3.conf"
            legacy.write_text("[write]\nenabled=true\n", encoding="utf-8")
            migrated = C.load_config(cfg_path, legacy_conf=legacy)
            self.assertEqual(migrated.safety.write_tier, "dsp_safe")
            self.assertFalse(cfg_path.exists())

    def test_default_legacy_path_when_path_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "opensc3"
            cfg_dir.mkdir(mode=0o700)
            (cfg_dir / "opensc3.conf").write_text("[write]\nenabled = true\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                self.assertEqual(C.load_config().safety.write_tier, "dsp_safe")

    def test_legacy_false_corrupt_symlink_or_existing_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            legacy = Path(tmp) / "opensc3.conf"

            legacy.write_text("[write]\nenabled=false\n", encoding="utf-8")
            self.assertEqual(C.load_config(cfg_path, legacy_conf=legacy).safety.write_tier, "off")

            legacy.write_text("not valid ini", encoding="utf-8")
            self.assertEqual(C.load_config(cfg_path, legacy_conf=legacy).safety.write_tier, "off")

            real_legacy = Path(tmp) / "real.conf"
            real_legacy.write_text("[write]\nenabled=true\n", encoding="utf-8")
            sym_legacy = Path(tmp) / "sym.conf"
            sym_legacy.symlink_to(real_legacy)
            self.assertEqual(C.load_config(cfg_path, legacy_conf=sym_legacy).safety.write_tier, "off")

            C.save_config(C.Config(), cfg_path)
            self.assertEqual(C.load_config(cfg_path, legacy_conf=real_legacy).safety.write_tier, "off")

            corrupt_cfg = Path(tmp) / "corrupt.toml"
            corrupt_cfg.write_text("[[broken", encoding="utf-8")
            self.assertEqual(C.load_config(corrupt_cfg, legacy_conf=real_legacy).safety.write_tier, "off")


class Validation(unittest.TestCase):
    def test_load_clamps_and_rejects_bools_and_bad_enums(self):
        raw = """
schema_version = 2

[safety]
write_tier = "unsafe"
cpu_ceiling_pct = 99
ram_ceiling_pct = 10
apply_mode = "instant"

[polling]
interval_ms = 100
background_mode = "full"

[profiles]
active = "../escape"
auto_apply_on_hotplug = "yes"
hotplug_settle_ms = 99999
on_button_overwrite = "silent"
ab_slot_b = "bad slug"

[obs]
enabled = 1
overlay_ws_enabled = true
overlay_ws_port = 80

[pipewire]
companion_filter_node = "bad\\nnode"
warn_double_processing = "nope"

[ui]
language = "de"
close_to_tray = 0
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(raw, encoding="utf-8")
            cfg = C.load_config(path)
            self.assertEqual(cfg.schema_version, 1)
            self.assertEqual(cfg.safety.write_tier, "off")
            self.assertEqual(cfg.safety.cpu_ceiling_pct, 96)
            self.assertEqual(cfg.safety.ram_ceiling_pct, 50)
            self.assertEqual(cfg.safety.apply_mode, "auto_debounced")
            self.assertEqual(cfg.polling.interval_ms, 500)
            self.assertEqual(cfg.polling.background_mode, "off")
            self.assertEqual(cfg.profiles.active, "")
            self.assertTrue(cfg.profiles.auto_apply_on_hotplug)
            self.assertEqual(cfg.profiles.hotplug_settle_ms, 10000)
            self.assertEqual(cfg.profiles.on_button_overwrite, "notify")
            self.assertEqual(cfg.profiles.ab_slot_b, "factory")
            self.assertTrue(cfg.obs.enabled)
            self.assertTrue(cfg.obs.overlay_ws_enabled)
            self.assertEqual(cfg.obs.overlay_ws_port, 1024)
            self.assertEqual(cfg.pipewire.companion_filter_node, "")
            self.assertTrue(cfg.pipewire.warn_double_processing)
            self.assertEqual(cfg.ui.language, "ru")
            self.assertTrue(cfg.ui.close_to_tray)

            bool_for_int = """
[safety]
cpu_ceiling_pct = true
ram_ceiling_pct = false
[polling]
interval_ms = true
[obs]
overlay_ws_port = false
"""
            path.write_text(bool_for_int, encoding="utf-8")
            cfg_bool = C.load_config(path)
            self.assertEqual(cfg_bool.safety.cpu_ceiling_pct, 92)
            self.assertEqual(cfg_bool.safety.ram_ceiling_pct, 88)
            self.assertEqual(cfg_bool.polling.interval_ms, 500)
            self.assertEqual(cfg_bool.obs.overlay_ws_port, 4466)

    def test_update_config_strict_errors(self):
        cfg = C.Config()
        invalid_patches = [
            {"unknown": {"a": 1}},
            {"safety.unknown": 1},
            {"a.b.c": 1},
            {"safety": "off"},
            {"safety.write_tier": "yolo"},
            {"polling.interval_ms": 499},
            {"polling.interval_ms": True},
            {"safety.cpu_ceiling_pct": 97},
            {"safety.ram_ceiling_pct": 49},
            {"profiles.active": "../evil"},
            {"profiles.ab_slot_b": "BadName"},
            {"obs.overlay_ws_port": 1023},
            {"obs.enabled": 1},
            {"pipewire.companion_filter_node": "line1\nline2"},
            {"pipewire.companion_filter_node": "x" * 129},
            {"ui.language": "fr"},
        ]
        for patch in invalid_patches:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                C.update_config(cfg, patch)
        with self.assertRaises(TypeError):
            C.update_config(cfg, "not-a-dict")  # type: ignore[arg-type]

    def test_save_rejects_invalid_config(self):
        bad = C.Config(safety=C.SafetyConfig(write_tier="invalid"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            with self.assertRaises(ValueError):
                C.save_config(bad, path)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
