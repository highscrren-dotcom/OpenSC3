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

    def test_snapshot_tiers_and_drc_group_params(self):
        nodes = _sample_nodes()
        nodes[W.LINE_TRIM] = [1, 0, W.q12(-2.0)]
        nodes[W.PITCH] = [1, -30]
        nodes[W.DRC_MON] = [
            1, 1000, 1,
            717, 1024,          # q (offset 3, count 2)
            -2000, -1850, -1200,  # threshold (offset 5, count 3)
            2, 4, 8,            # ratio (offset 8, count 3)
            5, 10, 20,          # attack (offset 11, count 3)
            50, 100, 250,       # release (offset 14, count 3)
            4096, W.q12(2.0),   # pregain (offset 17, count 2)
        ]
        safe_prof = PR.snapshot_to_profile("snap-safe", "Safe", nodes, tier="dsp_safe")
        safe_keys = dict(safe_prof.items)
        self.assertEqual(safe_keys["line.trim"], -2.0)
        self.assertIn("mic.trim", safe_keys)
        self.assertIn("eq.1.on", safe_keys)
        self.assertIn("gate.on", safe_keys)
        self.assertNotIn("pitch.on", safe_keys)
        self.assertNotIn("drc_mon.q", safe_keys)

        full_prof = PR.snapshot_to_profile("snap-full", "Full", nodes, tier="dsp_full")
        full_keys = dict(full_prof.items)
        self.assertEqual(full_keys["line.trim"], -2.0)
        self.assertEqual(full_keys["pitch.on"], "on")
        self.assertEqual(full_keys["pitch.semitones"], -3.0)
        self.assertEqual(full_keys["drc_mon.q"], (717 / 1024, 1.0))
        self.assertEqual(full_keys["drc_mon.threshold"], (-20.0, -18.5, -12.0))
        self.assertEqual(full_keys["drc_mon.ratio"], (2, 4, 8))
        self.assertEqual(full_keys["drc_mon.attack"], (5, 10, 20))
        self.assertEqual(full_keys["drc_mon.release"], (50, 100, 250))
        self.assertEqual(full_keys["drc_mon.pregain"], (0.0, 2.0))
        self.assertTrue(all(r.same for r in PR.diff(full_prof, nodes)))

        # Raw 0 in gain-unit GroupParam (drc_mon.pregain) cannot round-trip as finite dB and is skipped.
        nodes_zero_gain = {W.DRC_MON: list(nodes[W.DRC_MON])}
        nodes_zero_gain[W.DRC_MON][17] = 0
        zero_prof = PR.snapshot_to_profile("snap-zero", "Zero", nodes_zero_gain, tier="dsp_full")
        self.assertNotIn("drc_mon.pregain", dict(zero_prof.items))
        self.assertIn("drc_mon.q", dict(zero_prof.items))


class Milestone2ProfilesAndVoices(unittest.TestCase):
    def test_group_param_toml_roundtrip_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            prof = PR.Profile(
                name="drc-custom",
                title="DRC",
                tier="dsp_full",
                items=(
                    ("drc_mon.q", [0.7, 1.0]),
                    ("drc_mon.threshold", [-20, -18.5, -12]),
                    ("drc_mon.ratio", (2, 4, 8)),
                    ("drc_mon.attack", (5, 10, 20)),
                    ("drc_mon.release", (50, 100, 250)),
                    ("drc_mon.pregain", (0.0, 2.0)),
                ),
            )
            text = PR.profile_to_toml(prof)
            self.assertIn('"drc_mon.threshold" = [-20.0, -18.5, -12.0]', text)
            self.assertIn('"drc_mon.ratio" = [2, 4, 8]', text)
            PR.save_profile(prof, base_dir=base)
            loaded = PR.load_profile("drc-custom", base_dir=base)
            self.assertEqual(dict(loaded.items)["drc_mon.q"], (0.7, 1.0))
            self.assertEqual(dict(loaded.items)["drc_mon.threshold"], (-20.0, -18.5, -12.0))
            self.assertEqual(dict(loaded.items)["drc_mon.ratio"], (2, 4, 8))
            self.assertTrue(PR.lines(loaded))
            self.assertEqual(PR.diff(loaded, None)[0].now, "?")

            for bad_items in (
                (("drc_mon.q", []),),
                (("drc_mon.q", [0.7]),),
                (("drc_mon.q", [True, 1.0]),),
                (("drc_mon.q", ["0.7", 1.0]),),
                (("drc_mon.q", [float("nan"), 1.0]),),
                (("drc_mon.q", 0.7),),
                (("mic.trim", [1.0, 2.0]),),
            ):
                with self.subTest(bad_items=bad_items), self.assertRaises((ValueError, TypeError, W.WriteError)):
                    PR.profile_to_toml(PR.Profile(name="bad", title="Bad", items=bad_items, tier="dsp_full"))

    def test_voice_shadowing_rejected_and_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            voices = Path(tmp) / "voices"
            voices.mkdir(mode=0o700)
            shadow = voices / "robot.toml"
            shadow.write_text(
                'schema_version = 1\nname = "robot"\ntitle = "Shadow"\ntier = "dsp_full"\n[items]\n"vcpro.on" = "off"\n',
                encoding="utf-8",
            )
            good = PR.Profile(name="my_robot", title="My", items=(("vcpro.on", "on"),), tier="dsp_full")
            PR.save_profile(good, base_dir=voices, kind="voice")

            with self.assertLogs("opensc3.profiles", level="WARNING"):
                user_only = PR.list_profiles(base_dir=voices, kind="voice")
            self.assertEqual([p.name for p in user_only], ["my_robot"])

            with self.assertLogs("opensc3.profiles", level="WARNING"):
                presets = PR.list_voice_presets(base_dir=voices)
            robot_entries = [p for p in presets if p.name == "robot"]
            self.assertEqual(robot_entries, [PR.VOICE_PRESETS["robot"]])

            with self.assertLogs("opensc3.profiles", level="WARNING"):
                errs = PR.list_profile_errors(base_dir=voices, kind="voice")
            self.assertIn("robot.toml", errs)

    def test_duplicate_clamps_long_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            long_title = "А" * PR.MAX_TITLE_LEN
            src = PR.Profile(name="long", title=long_title, items=(("mic.trim", 0),))
            PR.save_profile(src, base_dir=base)
            dup = PR.duplicate_profile("long", "long-copy", base_dir=base)
            self.assertEqual(len(dup.title), PR.MAX_TITLE_LEN)
            self.assertTrue(dup.title.endswith(" (копия)"))
            self.assertEqual(dup.title, ("А" * (PR.MAX_TITLE_LEN - len(" (копия)"))) + " (копия)")

            spaced = PR.Profile(name="spaced", title="Б" * 111 + "   В", items=(("mic.trim", 0),))
            PR.save_profile(spaced, base_dir=base)
            dup_s = PR.duplicate_profile("spaced", "spaced-copy", base_dir=base)
            self.assertLessEqual(len(dup_s.title), PR.MAX_TITLE_LEN)
            self.assertEqual(dup_s.title, "Б" * 111 + " (копия)")

    def test_update_profile_metadata_and_rename(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            voices = Path(tmp) / "voices"
            orig = PR.Profile(
                name="alpha",
                title="Альфа",
                description="Исходное",
                notes=("n1",),
                items=(("mic.trim", 3.0),),
                draft=True,
                tier="dsp_safe",
            )
            PR.save_profile(orig, base_dir=base)

            upd = PR.update_profile_metadata(
                "alpha",
                title="Альфа 2",
                description="Новое описание",
                notes=("a", "b"),
                base_dir=base,
            )
            self.assertEqual(upd.title, "Альфа 2")
            self.assertEqual(upd.description, "Новое описание")
            self.assertEqual(upd.notes, ("a", "b"))
            self.assertEqual(upd.items, orig.items)
            self.assertTrue(upd.draft)
            self.assertEqual(stat.S_IMODE((base / "alpha.toml").stat().st_mode), 0o600)
            self.assertEqual(PR.load_profile("alpha", base_dir=base), upd)

            partial = PR.update_profile_metadata("alpha", description="Только описание", base_dir=base)
            self.assertEqual(partial.title, "Альфа 2")
            self.assertEqual(partial.notes, ("a", "b"))
            self.assertEqual(partial.description, "Только описание")

            for bad_slug in ("podcast", "factory"):
                with self.assertRaises(ValueError):
                    PR.update_profile_metadata(bad_slug, title="X", base_dir=base)
            with self.assertRaises(ValueError):
                PR.update_profile_metadata("robot", title="X", base_dir=voices, kind="voice")
            with self.assertRaises(ValueError):
                PR.update_profile_metadata("alpha", title="   ", base_dir=base)
            with self.assertRaises(ValueError):
                PR.update_profile_metadata("alpha", title="x" * (PR.MAX_TITLE_LEN + 1), base_dir=base)
            with self.assertRaises(TypeError):
                PR.update_profile_metadata("alpha", notes="not-a-list", base_dir=base)
            with self.assertRaises(FileNotFoundError):
                PR.update_profile_metadata("missing", title="X", base_dir=base)

            # Rename collisions & reserved rejections
            other = PR.Profile(name="beta", title="Бета", items=(("mic.trim", 0),))
            PR.save_profile(other, base_dir=base)
            with self.assertRaises(FileExistsError):
                PR.rename_profile("alpha", "beta", base_dir=base)
            self.assertTrue((base / "alpha.toml").exists())
            with self.assertRaises(ValueError):
                PR.rename_profile("alpha", "alpha", base_dir=base)
            with self.assertRaises(ValueError):
                PR.rename_profile("podcast", "gamma", base_dir=base)
            with self.assertRaises(ValueError):
                PR.rename_profile("alpha", "clean", base_dir=base)
            with self.assertRaises(ValueError):
                PR.rename_profile("alpha", "gamma", new_title="   ", base_dir=base)
            self.assertTrue((base / "alpha.toml").exists())
            with self.assertRaises(FileNotFoundError):
                PR.rename_profile("missing", "gamma", base_dir=base)

            renamed = PR.rename_profile("alpha", "gamma", new_title="Гамма", base_dir=base)
            self.assertEqual(renamed.name, "gamma")
            self.assertEqual(renamed.title, "Гамма")
            self.assertEqual(renamed.items, orig.items)
            self.assertFalse((base / "alpha.toml").exists())
            self.assertEqual(stat.S_IMODE((base / "gamma.toml").stat().st_mode), 0o600)
            self.assertEqual(PR.load_profile("gamma", base_dir=base), renamed)

            # Voice rename & reserved rejection
            v = PR.Profile(name="v1", title="Голос 1", items=(("vcpro.on", "on"),), tier="dsp_full")
            PR.save_profile(v, base_dir=voices, kind="voice")
            with self.assertRaises(ValueError):
                PR.rename_profile("robot", "v2", base_dir=voices, kind="voice")
            with self.assertRaises(ValueError):
                PR.rename_profile("v1", "robot", base_dir=voices, kind="voice")
            v2 = PR.rename_profile("v1", "v2", base_dir=voices, kind="voice")
            self.assertEqual(v2.name, "v2")
            self.assertEqual(v2.title, "Голос 1")
            self.assertFalse((voices / "v1.toml").exists())
            self.assertTrue((voices / "v2.toml").exists())

    def test_voice_presets_clear_spatial_fx(self):
        for slug in ("clear", "male", "female", "robot", "monster", "baby", "elder"):
            items = dict(PR.VOICE_PRESETS[slug].items)
            with self.subTest(slug=slug):
                self.assertEqual(items.get("reverb.on"), "off")
                self.assertEqual(items.get("plate.on"), "off")
                self.assertEqual(items.get("freqshift.on"), "off")
        self.assertEqual(dict(PR.VOICE_PRESETS["hall"].items).get("plate.on"), "on")
        self.assertEqual(dict(PR.VOICE_PRESETS["radio_fx"].items).get("freqshift.on"), "on")


if __name__ == "__main__":
    unittest.main()
