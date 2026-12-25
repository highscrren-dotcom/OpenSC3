"""Тесты профилей и голосов (opensc3/profiles.py)."""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opensc3 import profiles as PR
from opensc3 import write as W


def _sample_nodes() -> dict[int, list[int]]:
    eq = [1, 0, 10] + [0] * 50
    # Фильтр 1 включён: highpass 80 Гц Q 0.7 gain 0
    eq[3:8] = [1, 4, 80, 717, 0]
    # Фильтр 4 выключен: пустой слот
    eq[18:23] = [0, 0, 0, 0, 0]
    # Фильтр 7: сломанный (включён с freq=0) — не должен попасть в профиль как on
    eq[33:38] = [1, 0, 0, 717, 0]
    # Фильтр 8: невалидная промежуточная частота 10 Гц — должен быть пропущен
    eq[38:43] = [0, 0, 10, 717, 0]
    return {
        W.GATE: [1, -4500, 2, 3, 120],
        W.VOICE_EQ: eq,
        W.MIC_TRIM: [1, 0, W.q12(6.0)],
    }


class BuiltinsAndCompat(unittest.TestCase):
    def test_builtins_and_backwards_compat(self):
        self.assertIn("podcast", PR.PROFILES)
        self.assertIn("stream", PR.PROFILES)
        self.assertIn("radio", PR.PROFILES)
        self.assertIn("studio", PR.PROFILES)
        self.assertIn("clean", PR.PROFILES)
        for slug in ("podcast", "stream", "radio", "studio", "clean"):
            prof = PR.PROFILES[slug]
            plan = W.plan_write(prof.items, allowed_tier="dsp_safe")
            self.assertTrue(plan.writes, slug)
        for slug, vprof in PR.VOICE_PRESETS.items():
            plan = W.plan_write(vprof.items, allowed_tier="dsp_full")
            self.assertTrue(plan.writes, slug)
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "voices"
            all_v = PR.list_voice_presets(base_dir=vdir)
            self.assertEqual([v.name for v in all_v], list(PR.VOICE_PRESETS))
            self.assertEqual(PR.load_voice_preset("robot", base_dir=vdir), PR.VOICE_PRESETS["robot"])
        self.assertTrue(PR.PODCAST.draft)
        self.assertTrue(PR.PODCAST.builtin)
        self.assertFalse(PR.CLEAN.draft)
        self.assertTrue(PR.CLEAN.builtin)
        self.assertEqual(PR.CLEAN.title, "Без обработки")

        plan = W.plan_write(PR.CLEAN.items)
        self.assertEqual(len(plan.writes), 12)
        self.assertTrue(PR.lines(PR.CLEAN))
        self.assertEqual(PR.diff(PR.CLEAN, None)[0].now, "?")

    def test_xdg_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                self.assertEqual(PR.profiles_dir(), Path(tmp) / "opensc3" / "profiles")
                self.assertEqual(PR.voices_dir(), Path(tmp) / "opensc3" / "voices")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "relative/dir"}):
                self.assertEqual(PR.profiles_dir(), Path.home() / ".config" / "opensc3" / "profiles")
                self.assertEqual(PR.voices_dir(), Path.home() / ".config" / "opensc3" / "voices")


class SlugValidation(unittest.TestCase):
    def test_valid_and_invalid_slugs(self):
        for good in ("a", "0", "my-profile_1", "a" * 48):
            self.assertEqual(PR.validate_slug(good), good)
        for bad in ("", "A", "MyProfile", "-lead", "_lead", "../etc", "a/b", "a..b", "a b", "ok\n", "a" * 49, "a\x00b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                PR.validate_slug(bad)
        for reserved in ("podcast", "stream", "radio", "studio", "clean", "factory"):
            self.assertEqual(PR.validate_slug(reserved), reserved)
            with self.assertRaises(ValueError):
                PR.validate_slug(reserved, allow_reserved=False)


class CrudAndToml(unittest.TestCase):
    def test_save_load_list_duplicate_delete_and_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            prof = PR.Profile(
                name="stream-1",
                title="Стрим",
                items=(("mic.trim", 3.0), ("gate.on", "on"), ("eq.1.freq", 100)),
                notes=("заметка",),
                draft=False,
                description="Для трансляций",
                tier="dsp_safe",
            )
            saved = PR.save_profile(prof, base_dir=base)
            self.assertEqual(saved, base / "stream-1.toml")
            self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)

            loaded = PR.load_profile("stream-1", base_dir=base)
            self.assertEqual(loaded, prof)

            factory_prof = PR.Profile(name="factory", title="Как с завода", items=(("mic.trim", 0),), builtin=True)
            all_profs = PR.list_profiles(base_dir=base, factory_profile=factory_prof)
            self.assertEqual(
                [p.name for p in all_profs],
                ["podcast", "stream", "radio", "studio", "clean", "factory", "stream-1"],
            )

            dup = PR.duplicate_profile("podcast", "podcast-v2", "Подкаст v2", base_dir=base)
            self.assertEqual(dup.name, "podcast-v2")
            self.assertEqual(dup.title, "Подкаст v2")
            self.assertFalse(dup.builtin)
            self.assertEqual(dup.items, PR.PODCAST.items)

            dup_f = PR.duplicate_profile("factory", "factory-copy", base_dir=base, factory_profile=factory_prof)
            self.assertEqual(dup_f.title, "Как с завода (копия)")

            PR.delete_profile("stream-1", base_dir=base)
            with self.assertRaises(FileNotFoundError):
                PR.load_profile("stream-1", base_dir=base)

    def test_builtin_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            for reserved in ("podcast", "stream", "radio", "studio", "clean", "factory"):
                p = PR.Profile(name=reserved, title="X", items=(("mic.trim", 0),))
                with self.assertRaises(ValueError):
                    PR.save_profile(p, base_dir=base)
                with self.assertRaises(ValueError):
                    PR.delete_profile(reserved, base_dir=base)
                with self.assertRaises(ValueError):
                    PR.duplicate_profile("clean", reserved, base_dir=base)

    def test_corrupt_and_unsafe_files_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            base.mkdir(mode=0o700)
            good = PR.Profile(name="good", title="OK", items=(("mic.trim", 0),))
            PR.save_profile(good, base_dir=base)

            (base / "broken.toml").write_text("[items\nfoo = 1", encoding="utf-8")
            (base / "badparam.toml").write_text(
                'name = "badparam"\ntitle = "Bad"\n[items]\n"nonexistent.key" = 1\n',
                encoding="utf-8",
            )
            (base / "mismatch.toml").write_text(
                'name = "other"\ntitle = "Mismatch"\n[items]\n"mic.trim" = 0\n',
                encoding="utf-8",
            )
            (base / "podcast.toml").write_text(
                'name = "podcast"\ntitle = "Shadow"\n[items]\n"mic.trim" = 0\n',
                encoding="utf-8",
            )
            (base / "Bad Name.toml").write_text(
                'name = "bad"\ntitle = "BadName"\n[items]\n"mic.trim" = 0\n',
                encoding="utf-8",
            )
            link_target = Path(tmp) / "outside.toml"
            link_target.write_text(PR.profile_to_toml(PR.Profile(name="link", title="Link", items=(("mic.trim", 0),))),
                                   encoding="utf-8")
            (base / "link.toml").symlink_to(link_target)

            with self.assertLogs("opensc3.profiles", level="WARNING"):
                profs = PR.list_profiles(base_dir=base)
            self.assertEqual(
                [p.name for p in profs],
                ["podcast", "stream", "radio", "studio", "clean", "good"],
            )

            with self.assertLogs("opensc3.profiles", level="WARNING"):
                errs = PR.list_profile_errors(base_dir=base)
            self.assertEqual(
                set(errs),
                {"broken.toml", "badparam.toml", "mismatch.toml", "podcast.toml", "Bad Name.toml", "link.toml"},
            )

            with self.assertRaises(OSError):
                PR.load_profile("link", base_dir=base)
            with self.assertRaises(ValueError):
                PR.delete_profile("link", base_dir=base)
            with self.assertRaises(OSError):
                PR.save_profile(PR.Profile(name="link", title="X", items=(("mic.trim", 0),)), base_dir=base)

    def test_symlinked_dir_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            real_dir = Path(tmp) / "real"
            real_dir.mkdir()
            sym_dir = Path(tmp) / "sym"
            sym_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                PR.load_profile("foo", base_dir=sym_dir)
            with self.assertRaises(ValueError):
                PR.delete_profile("foo", base_dir=sym_dir)
            with self.assertRaises(OSError):
                PR.save_profile(PR.Profile(name="foo", title="Foo", items=(("mic.trim", 0),)), base_dir=sym_dir)
            with self.assertLogs("opensc3.profiles", level="WARNING"):
                errs = PR.list_profile_errors(base_dir=sym_dir)
            self.assertIn("sym", errs)

    def test_voices_kind_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            voices = Path(tmp) / "voices"
            v = PR.Profile(name="warm-voice", title="Тёплый", items=(("mic.trim", 2),))
            PR.save_profile(v, base_dir=voices, kind="voice")
            self.assertEqual([p.name for p in PR.list_profiles(base_dir=voices, kind="voice")], ["warm-voice"])
            self.assertEqual(PR.load_profile("warm-voice", base_dir=voices, kind="voice"), v)
            PR.delete_profile("warm-voice", base_dir=voices, kind="voice")
            self.assertEqual(PR.list_profiles(base_dir=voices, kind="voice"), [])

            for reserved in ("robot", "clear"):
                bad = PR.Profile(name=reserved, title="Bad", items=(("vcpro.on", "on"),), tier="dsp_full")
                with self.assertRaises(ValueError):
                    PR.save_profile(bad, base_dir=voices, kind="voice")
                with self.assertRaises(ValueError):
                    PR.delete_profile(reserved, base_dir=voices, kind="voice")
                with self.assertRaises(ValueError):
                    PR.duplicate_profile("robot", reserved, base_dir=voices, kind="voice")

            copied = PR.duplicate_profile("robot", "my_robot", "Мой робот", base_dir=voices, kind="voice")
            self.assertEqual(copied.name, "my_robot")
            self.assertEqual(copied.title, "Мой робот")
            self.assertFalse(copied.builtin)
            self.assertEqual(copied.items, PR.VOICE_PRESETS["robot"].items)

    def test_export_import_and_validation(self):
        prof = PR.Profile(name="custom", title="Свой", items=(("gate.on", True), ("eq.1.type", "highpass")))
        text = PR.export_toml(prof)
        self.assertIn('"gate.on" = "on"', text)
        imported = PR.import_toml(text)
        self.assertEqual(imported.items, (("gate.on", "on"), ("eq.1.type", "highpass")))

        nested = """
title = "Вложенный"
[items.eq.1]
type = "peak"
freq = 300
"""
        parsed_nested = PR.profile_from_toml(nested, slug_hint="nested-eq")
        self.assertEqual(parsed_nested.name, "nested-eq")
        self.assertEqual(parsed_nested.items, (("eq.1.type", "peak"), ("eq.1.freq", 300)))

        with self.assertRaises(W.WriteError):
            PR.profile_from_toml('name = "bad"\n[items]\n"mic.trim" = true\n')
        with self.assertRaises(W.WriteError):
            PR.profile_from_toml('name = "bad"\n[items]\n"mic.trim" = 999\n')
        with self.assertRaises(ValueError):
            PR.profile_to_toml(PR.Profile(name="dup", title="Dup", items=(("mic.trim", 0), ("mic.trim", 1))))


class SnapshotConversion(unittest.TestCase):
    def test_snapshot_to_profile_filters_invalid_and_matches_diff(self):
        nodes = _sample_nodes()
        prof = PR.snapshot_to_profile("snap-1", "Снимок", nodes, notes=("auto",))
        by_key = dict(prof.items)
        self.assertEqual(by_key["eq.1.type"], "highpass")
        self.assertEqual(by_key["eq.1.freq"], 80)
        self.assertEqual(by_key["eq.1.on"], "on")
        self.assertEqual(by_key["eq.4.freq"], 0)
        self.assertEqual(by_key["eq.4.on"], "off")
        self.assertNotIn("eq.7.on", by_key)
        self.assertNotIn("eq.8.freq", by_key)
        self.assertEqual(by_key["gate.threshold"], -45.0)
        self.assertEqual(by_key["mic.trim"], 6.0)
        self.assertTrue(all(r.same for r in PR.diff(prof, nodes)))

        subset = PR.snapshot_to_profile("snap-2", "Subset", nodes, keys=("mic.trim", "gate.on"))
        self.assertEqual(subset.items, (("mic.trim", 6.0), ("gate.on", "on")))

        with self.assertRaises(W.WriteError):
            PR.snapshot_to_profile("snap-bad", "Bad", nodes, keys=("unknown.key",))

        voice_snap = PR.snapshot_to_profile("voice-1", "Voice", nodes, kind="voice")
        self.assertEqual(voice_snap.items, ())


if __name__ == "__main__":
    unittest.main()
