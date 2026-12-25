"""Расшифровка блоков на настоящих числах SC3 (дамп 07.10.2026) — то, что видели глазами в docs/RESEARCH.md §12.4."""
import struct
import unittest

from opensc3 import layouts as L
from tests.fake import BLOCKS


def body(ctrl):
    return bytes.fromhex(BLOCKS[ctrl].replace(" ", ""))


class Blocks(unittest.TestCase):
    def test_query(self):
        q = L.query(body(0x02))
        self.assertEqual((q["ram_kb"], q["mcps"], q["auto_refresh"], q["cpu_mhz"], q["ram_max_kb"]),
                         (188, 278, 1, 320, 320))

    def test_system_sample_rate(self):
        self.assertEqual(L.sample_rate(L.system(body(0x01))["sr_index"]), 44100)

    def test_adc1_mic(self):
        a = L.adc(body(0x07))
        self.assertEqual((a["channels"], a["mute"], a["vol_l"], a["hpf"], a["dc_blocker"]), (3, 0, 4092, 0, 1))
        self.assertAlmostEqual(L.adc_vol_db(4095), 0.0)

    def test_pga1(self):
        p = L.pga1(body(0x06))
        self.assertEqual((p["mic1_gain"], p["mic1_boost"]), (15, 0))
        self.assertAlmostEqual(L.mic_pga_db(15), 0.42)
        self.assertEqual(L.MIC_BOOST[0], "выкл.")

    def test_agc1_gate_off(self):
        g = L.agc(body(0x08))
        self.assertEqual((g["mode"], g["gate_en"], g["gate_threshold"], g["frame_time"]), (0, 0, 5, 10))

    def test_nodes(self):
        self.assertAlmostEqual(L.q12_db(4096), 0.0)
        self.assertAlmostEqual(L.q12_db(7284), 5.0, places=1)
        at = L.autotune([1, 67, 110, 1])
        self.assertEqual((at["key"], at["snap"]), ("C", "n"))
        self.assertEqual(L.autotune([0, ord("X"), 117, 0])["key"], "хроматический")
        e = L.eq([1, 0, 2, 0, 4, 50, 717, 0, 1, 3, 16000, 717, 0, 1, 1, 350, 724, 512] + [0] * 35)
        self.assertEqual([(f["type"], f["f0"], f["gain_db"]) for f in e["filters"]],
                         [("lowpass", 16000, 0.0), ("lowshelf", 350, 2.0)])

    def test_bounds_checks(self):
        with self.assertRaises(ValueError):
            L.version(b"\x31\x00")
        with self.assertRaises(struct.error):
            L.query(b"\xff\x01\x02")
        with self.assertRaises(ValueError):
            L.eq([0] * 10)
        with self.assertRaises(ValueError):
            L.autotune([1, 67])
        self.assertIsNone(L.mic_pga_db(True))
        self.assertIsNone(L.mic_pga_db(-1))
        self.assertIsNone(L.mic_pga_db(99))

    def test_extra_decoders(self):
        self.assertEqual(L.expander([1, -4500, 2, 3, 120]),
                         {"enable": 1, "threshold_db": -45.0, "ratio": 2, "attack_ms": 3, "release_ms": 120})
        self.assertEqual(L.pitch_shifter([1, -55]), {"enable": 1, "key": -55})
        self.assertEqual(L.voice_changer([1, 10, -5]), {"enable": 1, "pitch": 10, "formant": -5})
        self.assertEqual(L.echo([1, 3000, 50, 120, 100, 500]),
                         {"enable": 1, "fc": 3000, "attenuation": 50, "delay": 120, "direct": 100, "max_delay": 500})
        self.assertEqual(L.reverb([1, 100, 40, 80, 50, 60, 0]),
                         {"enable": 1, "dry": 100, "wet": 40, "width": 80, "roomsize": 50, "damping": 60, "mono": 0})
        self.assertEqual(L.plate_reverb([1, 4000, 1, 10, 50, 60, 30, 40])["highcut_freq"], 4000)
        self.assertEqual(L.freq_shifter([1, 5]), {"enable": 1, "deltaf": 5})
        self.assertEqual(L.howling([1, 1]), {"enable": 1, "mode": 1})
        d = L.drc([1, 200, 0, 707, 707, -2000, -1500, -1000, 4, 3, 2, 5, 5, 5, 50, 50, 50, 4096, 0])
        self.assertEqual(d["threshold_db"], (-20.0, -15.0, -10.0))
        self.assertEqual(d["pregain1_db"], 0.0)
        self.assertEqual(L.gain_node([1, 0, 4096]), {"enable": 1, "mute": 0, "gain": 4096, "gain_db": 0.0})
        self.assertEqual(L.pga0(b"\xff" + struct.pack("<2H", 1, 0)), {"line1_en": 1, "line2_en": 0})
        for fn in (L.expander, L.pitch_shifter, L.voice_changer, L.echo, L.reverb,
                   L.plate_reverb, L.freq_shifter, L.howling, L.drc, L.gain_node):
            with self.assertRaises(ValueError, msg=fn.__name__):
                fn([0])


if __name__ == "__main__":
    unittest.main()
