"""Тесты локального заводского снимка (opensc3/factory.py)."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from opensc3 import factory as F
from opensc3 import profiles as PR
from opensc3 import protocol as P
from opensc3 import write as W


def _synth_nodes() -> dict[int, list[int]]:
    eq = [1, 0, 10] + [0] * 50
    eq[3:8] = [1, 4, 50, 717, 0]        # highpass 50 Гц (valid enabled)
    eq[18:23] = [0, 0, 0, 0, 0]         # пустой выключенный слот
    eq[33:38] = [1, 0, 0, 717, 0]       # сломанный включённый слот (пропустить eq.7.on)
    eq[38:43] = [0, 0, 12, 717, 0]      # недопустимое freq=12 (пропустить eq.8.freq)
    return {
        0x81: [0, 1, 2],
        W.GATE: [0, -4500, 2, 3, 20],
        0x86: [1, 100],
        W.VOICE_EQ: eq,
        W.MIC_TRIM: [1, 0, W.q12(0.0)],
        W.LINE_TRIM: [1, 0, W.q12(-3.0)],
    }


class BaselineStorage(unittest.TestCase):
    def test_default_path_respects_absolute_xdg_data_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                self.assertEqual(F.default_baseline_path(), Path(tmp) / "opensc3" / "factory-v22.json")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "rel/data"}):
                self.assertEqual(F.default_baseline_path(), Path.home() / ".local" / "share" / "opensc3" / "factory-v22.json")

    def test_save_and_load_strip_non_numeric_and_out_of_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "opensc3" / "factory-v22.json"
            dirty = {
                0x00: [1, 2],                # вне NODE_MIN..NODE_MAX
                0x80: [1, 2],                # вне NODE_MIN..NODE_MAX
                0xB7: [1, 2],                # вне NODE_MIN..NODE_MAX
                "0x82": [1, 2],              # строковый ключ — пропуск
                0x82: [0, -4500, 2, 3, 20],
                0x83: {"name": "1:Te" + "st Node", "values": [1, 2]},  # не последовательность int
                0x84: [True, 0],             # bool — отбросить весь узел
                0x85: [40000],               # вне int16
                0xAC: [1, 0, 4096],
            }
            saved = F.save_baseline(dirty, path=out)  # type: ignore[arg-type]
            self.assertEqual(saved, out)
            self.assertEqual(stat.S_IMODE(out.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

            text = out.read_text(encoding="utf-8")
            self.assertNotIn("name", text)
            self.assertNotIn("Te" + "st Node", text)

            loaded = F.load_baseline(out)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["firmware"], P.V22_VERSION.hex())
            self.assertEqual(loaded["source"], "cold_boot")
            self.assertEqual(loaded["nodes"], {0x82: [0, -4500, 2, 3, 20], 0xAC: [1, 0, 4096]})

    def test_load_rejects_corrupt_symlink_wrong_schema_and_strips_injected_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(F.load_baseline(Path(tmp) / "missing.json"))

            corrupt = Path(tmp) / "corrupt.json"
            corrupt.write_text("{broken", encoding="utf-8")
            self.assertIsNone(F.load_baseline(corrupt))

            bad_schema = Path(tmp) / "schema.json"
            bad_schema.write_text(json.dumps({"schema_version": 9, "firmware": "00", "nodes": {"0x82": [0]}}),
                                  encoding="utf-8")
            self.assertIsNone(F.load_baseline(bad_schema))

            injected = Path(tmp) / "injected.json"
            injected.write_text(
                json.dumps({"schema_version": 1, "firmware": P.V22_VERSION.hex(),
                            "nodes": {"0x82": [0, -4500, 2, 3, 20], "name": "1:In" + "jected Name"}}),
                encoding="utf-8",
            )
            loaded = F.load_baseline(injected)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["nodes"], {0x82: [0, -4500, 2, 3, 20]})

            link = Path(tmp) / "link.json"
            link.symlink_to(injected)
            self.assertIsNone(F.load_baseline(link))


class ImportCleanDump(unittest.TestCase):
    def test_import_strips_node_names_and_accepts_spaced_or_compact_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump_path = Path(tmp) / "dump.json"
            out_path = Path(tmp) / "factory-v22.json"
            fake_fw_name = "1:Sy" + "nth Node"
            nodes = _synth_nodes()
            dump = {
                "version": P.V22_VERSION.hex(" "),
                "fc": "ff 01 02 03 04",
                "system": {"0x00 version": P.V22_VERSION.hex(" ")},
                "nodes": {
                    f"{addr:#04x}": {"name": fake_fw_name, "type": 1, "raw": "00 00", "values": vals}
                    for addr, vals in nodes.items()
                },
            }
            dump["nodes"]["0xb7"] = {"name": fake_fw_name, "values": [1, 2, 3]}
            dump_path.write_text(json.dumps(dump), encoding="utf-8")

            saved = F.import_clean_dump(dump_path, out_path)
            self.assertEqual(saved, out_path)
            raw_text = out_path.read_text(encoding="utf-8")
            self.assertNotIn("name", raw_text)
            self.assertNotIn(fake_fw_name, raw_text)
            self.assertNotIn("0xb7", raw_text)

            loaded = F.load_baseline(out_path)
            assert loaded is not None
            self.assertEqual(loaded["source"], "import_dump")
            self.assertEqual(loaded["nodes"][W.GATE], nodes[W.GATE])

            dump["version"] = P.V22_VERSION.hex()
            dump_path.write_text(json.dumps(dump), encoding="utf-8")
            F.import_clean_dump(dump_path, out_path)
            self.assertIsNotNone(F.load_baseline(out_path))

    def test_import_rejects_wrong_firmware_oversize_symlink_and_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "out.json"
            wrong_fw = Path(tmp) / "wrong.json"
            wrong_fw.write_text(json.dumps({"version": "31 00 01 01 01 21 06", "nodes": {"0x82": {"values": [0]}}}),
                                encoding="utf-8")
            with self.assertRaises(ValueError):
                F.import_clean_dump(wrong_fw, out_path)

            empty = Path(tmp) / "empty.json"
            empty.write_text(json.dumps({"version": P.V22_VERSION.hex(), "nodes": {"0x82": {"values": None}}}),
                             encoding="utf-8")
            with self.assertRaises(ValueError):
                F.import_clean_dump(empty, out_path)

            huge = Path(tmp) / "huge.json"
            huge.write_bytes(b" " * (F.MAX_DUMP_BYTES + 1))
            with self.assertRaises(ValueError):
                F.import_clean_dump(huge, out_path)

            link = Path(tmp) / "link.json"
            link.symlink_to(wrong_fw)
            with self.assertRaises(ValueError):
                F.import_clean_dump(link, out_path)

            with self.assertRaises(ValueError):
                F.import_clean_dump(Path(tmp), out_path)


class FactoryProfile(unittest.TestCase):
    def test_factory_profile_roundtrip_and_integration(self):
        self.assertIsNone(F.factory_profile(None))
        self.assertIsNone(F.factory_profile({"nodes": {}}))
        with self.assertRaises(ValueError):
            F.factory_profile({"nodes": _synth_nodes()}, tier="invalid")

        nodes = _synth_nodes()
        baseline = {"firmware": P.V22_VERSION.hex(), "source": "cold_boot", "nodes": nodes}
        prof = F.factory_profile(baseline)
        self.assertIsNotNone(prof)
        assert prof is not None
        self.assertEqual(prof.name, "factory")
        self.assertEqual(prof.title, "Как с завода")
        self.assertTrue(prof.builtin)
        self.assertFalse(prof.draft)

        by_key = dict(prof.items)
        self.assertEqual(by_key["mic.trim"], 0.0)
        self.assertEqual(by_key["line.trim"], -3.0)
        self.assertEqual(by_key["eq.1.on"], "on")
        self.assertEqual(by_key["eq.1.freq"], 50)
        self.assertEqual(by_key["eq.4.freq"], 0)
        self.assertEqual(by_key["eq.4.on"], "off")
        self.assertNotIn("eq.7.on", by_key)
        self.assertNotIn("eq.8.freq", by_key)
        self.assertTrue(all(r.same for r in PR.diff(prof, nodes)))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "profiles"
            listed = PR.list_profiles(base_dir=base, factory_profile=prof)
            self.assertEqual(
                [p.name for p in listed],
                ["podcast", "stream", "radio", "studio", "clean", "factory"],
            )
            copied = PR.duplicate_profile("factory", "my-factory", base_dir=base, factory_profile=prof)
            self.assertEqual(copied.items, prof.items)
            self.assertFalse(copied.builtin)

    def test_factory_profile_respects_tier_attribute_when_present(self):
        nodes = _synth_nodes()
        baseline = {"firmware": P.V22_VERSION.hex(), "source": "cold_boot", "nodes": nodes}
        fake_param = replace(W.BY_KEY["line.trim"])
        object.__setattr__(fake_param, "tier", "dsp_full")
        patched_params = tuple(fake_param if p.key == "line.trim" else p for p in W.PARAMS)
        patched_slot = {**W.BY_SLOT, (fake_param.addr, fake_param.idx): fake_param}
        with mock.patch.object(W, "PARAMS", patched_params), mock.patch.object(W, "BY_SLOT", patched_slot):
            safe_prof = F.factory_profile(baseline, tier="dsp_safe")
            full_prof = F.factory_profile(baseline, tier="dsp_full")
        assert safe_prof is not None and full_prof is not None
        self.assertNotIn("line.trim", dict(safe_prof.items))
        self.assertIn("line.trim", dict(full_prof.items))

    def test_factory_profile_full_tier_restores_drc_group_params(self):
        drc_raw = [
            1, 800, 2,
            717, 1024,            # q
            -2400, -1850, -1000,  # threshold
            2, 4, 6,              # ratio
            5, 10, 15,            # attack
            60, 120, 240,         # release
            4096, W.q12(1.5),     # pregain
        ]
        nodes = {
            **_synth_nodes(),
            W.DRC_MUSIC: list(drc_raw),
            W.DRC_MON: list(drc_raw),
            W.DRC_REC: list(drc_raw),
        }
        baseline = {"firmware": P.V22_VERSION.hex(), "source": "cold_boot", "nodes": nodes}
        safe_prof = F.factory_profile(baseline, tier="dsp_safe")
        full_prof = F.factory_profile(baseline, tier="dsp_full")
        assert safe_prof is not None and full_prof is not None
        safe_items = dict(safe_prof.items)
        full_items = dict(full_prof.items)

        for prefix in ("drc_music", "drc_mon", "drc_rec"):
            for suffix in ("q", "threshold", "ratio", "attack", "release", "pregain"):
                self.assertNotIn(f"{prefix}.{suffix}", safe_items)
                self.assertIn(f"{prefix}.{suffix}", full_items)
            self.assertEqual(full_items[f"{prefix}.q"], (717 / 1024, 1.0))
            self.assertEqual(full_items[f"{prefix}.threshold"], (-24.0, -18.5, -10.0))
            self.assertEqual(full_items[f"{prefix}.ratio"], (2, 4, 6))
            self.assertEqual(full_items[f"{prefix}.attack"], (5, 10, 15))
            self.assertEqual(full_items[f"{prefix}.release"], (60, 120, 240))
            self.assertEqual(full_items[f"{prefix}.pregain"], (0.0, 1.5))
        self.assertTrue(all(r.same for r in PR.diff(full_prof, nodes)))

        # Zero gain in DRC pregain is safely skipped instead of producing -inf.
        nodes_zero = dict(nodes)
        nodes_zero[W.DRC_MON] = list(drc_raw)
        nodes_zero[W.DRC_MON][18] = 0
        prof_zero = F.factory_profile({"firmware": P.V22_VERSION.hex(), "nodes": nodes_zero}, tier="dsp_full")
        assert prof_zero is not None
        zero_items = dict(prof_zero.items)
        self.assertNotIn("drc_mon.pregain", zero_items)
        self.assertIn("drc_mon.q", zero_items)
        self.assertIn("drc_music.pregain", zero_items)


if __name__ == "__main__":
    unittest.main()
