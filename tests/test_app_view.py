"""Представление окна и трея (opensc3/app/view.py): без Qt, без устройства."""
import pathlib
import re
import struct
import unittest

from opensc3 import write as W
from opensc3.app import view
from opensc3.model import AppState, AudioState, Channel, Link, Live, Sc3State

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO = ROOT / "design" / "panel" / "scenes" / "DemoState.qml"
# их считает бэкенд, а не qml_state: опрос, уровни, предохранитель записи и ждущая запись ручки MIC
BACKEND_ONLY = {
    "busy", "polling", "levelIn", "levelOut", "writeEnabled", "trimMicPending",
    "profileHint", "writeTitle", "writeDone", "writeTotal",  # + меню профиля и прогресс записи
    # свойства Track 2D (DemoState.qml)
    "writeTier", "lang", "dspLoadPct", "dspRamPct", "doubleProcessingWarning",
    "daemonConnected", "factoryAvailable", "config", "voices", "profileErrors", "abActive",
    # RTA, тест голоса (5 с в RAM) и URL OBS-оверлея
    "rtaEnabled", "rtaBins", "voiceCheckState", "voiceCheckProgress",
    "voiceCheckHasClip", "voiceCheckNote", "overlayUrl",
    # Milestone 3: дрейф, история записи, обратная связь по операциям с профилями
    "drift", "driftProfile", "canUndo", "undoSummary", "writeHistory",
    "profileActionStatus", "profileActionError",
}


def demo_names() -> set[str]:
    text = DEMO.read_text()
    return set(re.findall(r"^\s*(?:readonly\s+)?property\s+\w+\s+(\w+)", text, re.MULTILINE))


def reader_like(**kw) -> Sc3State:
    """То, что сейчас умеет reader.read_state: ползунки Mic и Line In, Mute микрофона, ELECTRIC, голос выкл."""
    base = {"link": Link.CONNECTED, "firmware": "V22", "read_at": 0.0, "mic": Channel(fader=0.8, muted=False),
            "line_in": Channel(fader=0.52), "voice": "", "electric_key": "C"}
    base.update(kw)
    return Sc3State(**base)


class Shape(unittest.TestCase):
    def test_same_shape_as_demo_state(self):
        """Макеты и окно рисуют одни компоненты: у DemoState.qml и бэкенда одинаковые свойства."""
        props = set(view.qml_state(AppState(), 0.0)) | BACKEND_ONLY
        self.assertEqual(props, demo_names())


class Unknown(unittest.TestCase):
    def test_nothing_known_by_default(self):
        p = view.qml_state(AppState(), 0.0)
        self.assertEqual(p["link"], "disconnected")
        self.assertFalse(p["connected"])
        for name in ("faderMic", "faderLineIn", "faderHeadphone", "faderLineOut", "muteMic", "voice",
                     "electricKey", "trimMic", "trimLineIn", "micMonitor", "phantom"):
            self.assertTrue(p["unknown"].get(name), name)
        self.assertEqual(p["dsp"], {})          # ни одного выдуманного числа для ящиков
        self.assertEqual(p["profiles"], [])

    def test_reader_state(self):
        p = view.qml_state(AppState(sc3=reader_like(), live=Live.OFF), 0.0)
        self.assertTrue(p["connected"])
        self.assertAlmostEqual(p["faderMic"], 0.8)
        self.assertEqual(p["electricKey"], "C")
        self.assertEqual(p["voice"], "")
        for name in ("faderMic", "faderLineIn", "muteMic", "voice", "electricKey"):
            self.assertNotIn(name, p["unknown"])
        for name in ("faderHeadphone", "faderLineOut", "muteLineIn", "micMonitor", "trimMic"):
            self.assertIn(name, p["unknown"])

    def test_voice_as_printed(self):
        p = view.qml_state(AppState(sc3=reader_like(voice="monster")), 0.0)
        self.assertEqual(p["voice"], "Monster")
        p = view.qml_state(AppState(sc3=reader_like(voice=None)), 0.0)
        self.assertEqual(p["voice"], "")
        self.assertTrue(p["unknown"]["voice"])


class Guess(unittest.TestCase):
    def test_guessed_mute_marked(self):
        guessed = Channel(fader=0.8, muted=True, muted_guess=True)
        p = view.qml_state(AppState(sc3=reader_like(mic=guessed, line_in=guessed)), 0.0)
        self.assertEqual(p["guess"], {"muteMic": True, "muteLineIn": True})
        self.assertTrue(p["muteMic"])
        p = view.qml_state(AppState(sc3=reader_like(mic=Channel(fader=0.0))), 0.0)
        self.assertEqual(p["guess"], {})
        self.assertTrue(p["unknown"]["muteMic"])     # ноль громкости: mute неизвестен
        st = AppState(sc3=reader_like(mic=guessed), audio=AudioState(present=True, pw_muted=False))
        self.assertIn("заглушён на корпусе (по догадке)", view.tray_tooltip(st, 0.0))


class Live_(unittest.TestCase):
    def test_unknown_live_freezes_like_on_air(self):
        for live, on_air, frozen in ((Live.OFF, False, False), (Live.ON, True, True), (Live.UNKNOWN, False, True)):
            p = view.qml_state(AppState(live=live), 0.0)
            self.assertEqual((p["live"], p["onAir"], p["frozen"]), (live.value, on_air, frozen))

    def test_on_air_time(self):
        st = AppState(live=Live.ON, live_since=1000.0)
        self.assertEqual(view.qml_state(st, 1000.0 + 5025)["onAirTime"], "1:23:45")
        self.assertEqual(view.qml_state(AppState(live=Live.ON), 5.0)["onAirTime"], "")


class Meter(unittest.TestCase):
    def test_db_to_level(self):
        self.assertEqual(view.db_to_level(None), 0.0)
        self.assertEqual(view.db_to_level(-100.0), 0.0)
        self.assertEqual(view.db_to_level(0.0), 1.0)
        self.assertAlmostEqual(view.db_to_level(-27.0), 0.5)

    def test_ballistics(self):
        self.assertEqual(view.meter_step(0.2, 0.9, 0.04), 0.9)           # вверх — сразу
        down = view.meter_step(0.9, 0.0, 0.04)
        self.assertTrue(0.0 < down < 0.9)                               # вниз — плавно
        self.assertEqual(view.meter_step(0.9, 0.0, 10.0), 0.0)

    def test_levels_from_audio(self):
        st = AppState(audio=AudioState(present=True, to_pc_db=0.0, from_pc_db=None))
        self.assertEqual(view.levels(st), (1.0, 0.0))


class Tray(unittest.TestCase):
    def st(self, link=Link.CONNECTED, live=Live.OFF, pw=False, hw=False):
        return AppState(sc3=reader_like(link=link, mic=Channel(fader=0.8, muted=hw)), live=live,
                        audio=AudioState(present=True, pw_muted=pw))

    def test_icons(self):
        self.assertEqual(view.tray_icon(self.st(link=Link.DISCONNECTED, pw=True)), "disconnected")
        self.assertEqual(view.tray_icon(self.st()), "connected")
        self.assertEqual(view.tray_icon(self.st(pw=True)), "muted")
        self.assertEqual(view.tray_icon(self.st(hw=True)), "muted")
        self.assertEqual(view.tray_icon(self.st(live=Live.ON)), "onair")
        self.assertEqual(view.tray_icon(self.st(live=Live.ON, pw=True)), "onair-muted")
        self.assertEqual(view.tray_icon(self.st(live=Live.UNKNOWN)), "connected")  # не красим догадкой
        self.assertEqual(view.tray_icon(self.st(link=Link.NO_ACCESS)), "connected")

    def test_icon_files_exist(self):
        png = ROOT / "opensc3" / "app" / "icons" / "png"
        for name in ("connected", "muted", "disconnected", "onair", "onair-muted"):
            for size in (22, 32):
                for theme in ("dark", "light"):
                    for suffix in ("", "@2x"):
                        self.assertTrue((png / f"sc3-{name}-{size}-{theme}{suffix}.png").is_file())

    def test_tooltip(self):
        tip = view.tray_tooltip(self.st(live=Live.ON, pw=True), 0.0)
        self.assertIn("SC3 подключён", tip)
        self.assertIn("PipeWire", tip)
        tip_en = view.tray_tooltip(self.st(live=Live.ON, pw=True), 0.0, lang="en")
        self.assertIn("SC3 connected", tip_en)
        self.assertIn("microphone muted (PipeWire)", tip_en)
        self.assertIn("on air", tip_en)
        self.assertIn("PipeWire", tip)
        self.assertIn("в эфире", tip)
        st_prof = AppState(sc3=reader_like(), profile="Подкаст")
        self.assertIn("Подкаст", view.tray_tooltip(st_prof, 0.0))


def _make_eq(on: int = 1, pregain_raw: int = 512, band0=(1, 0, 1000, 1024, -512)) -> tuple[int, ...]:
    vals = [on, pregain_raw, 1, *band0] + [0] * (5 * 9)
    assert len(vals) == 53
    return tuple(vals)


def _make_drc(on: int = 1, fc: int = 1200, mode: int = 2, p1: int = 4096, p2: int = 0) -> tuple[int, ...]:
    return (on, fc, mode, 724, 1024, -1800, -1200, -600, 4, 3, 2, 10, 20, 30, 120, 150, 200, p1, p2)


def _pack_block(*words: int, prefix: bytes = b"\xff") -> bytes:
    return prefix + struct.pack(f"<{len(words)}H", *words)


class DspBuilders(unittest.TestCase):
    def test_duration_text_guards_non_finite(self):
        self.assertEqual(view.duration_text(0), "0:00:00")
        self.assertEqual(view.duration_text(-15.5), "0:00:00")
        self.assertEqual(view.duration_text(5025), "1:23:45")
        self.assertEqual(view.duration_text(float("nan")), "0:00:00")
        self.assertEqual(view.duration_text(float("inf")), "0:00:00")
        self.assertEqual(view.duration_text(float("-inf")), "0:00:00")

    def test_eq_data_pregain_and_short(self):
        d = view.eq_data(_make_eq(on=1, pregain_raw=-512))
        self.assertTrue(d["on"])
        self.assertEqual(d["pregainDb"], -2.0)
        self.assertEqual(len(d["slots"]), 10)
        self.assertEqual(len(d["bands"]), 1)
        self.assertEqual(d["bands"][0]["f"], 1000)
        off = view.eq_data(_make_eq(on=0, pregain_raw=256))
        self.assertFalse(off["on"])
        self.assertEqual(off["pregainDb"], 1.0)
        self.assertEqual(len(off["bands"]), 1)
        self.assertEqual(off["bands"][0]["f"], 1000)
        short = view.eq_data((1, 0, 0))
        self.assertEqual(short, {"on": False, "pregainDb": 0.0, "bands": [], "slots": []})

    def test_gate_data_raw_and_short(self):
        d = view.gate_data((1, -4550, 3, 5, 180))
        self.assertTrue(d["on"])
        self.assertEqual(d["raw"], {"on": True, "thresholdDb": -45.5, "ratio": 3, "attackMs": 5, "releaseMs": 180})
        self.assertEqual(len(d["rows"]), 4)
        self.assertEqual(view.gate_data((1, -4500)), {})

    def test_trim_data_db_and_short(self):
        d = view.trim_data((1, 0, W.q12(3.0)))
        self.assertAlmostEqual(d["db"], 3.0, places=1)
        self.assertIn("value", d)
        self.assertIn("fraction", d)
        self.assertIn("centre", d)
        self.assertEqual(len(d["ticks"]), 3)
        muted = view.trim_data((1, 1, 0))
        self.assertEqual(muted["db"], W.TRIM_DB[0])
        self.assertEqual(view.trim_data((1,)), {})

    def test_drc_data_and_short(self):
        d = view.drc_data(_make_drc(on=1, fc=1500, mode=2, p1=4096, p2=0))
        self.assertTrue(d["on"])
        self.assertEqual(d["fc"], 1500)
        self.assertEqual(d["mode"], 2)
        self.assertEqual(len(d["q"]), 2)
        self.assertEqual(d["threshold"], [-18.0, -12.0, -6.0])
        self.assertEqual(d["ratio"], [4, 3, 2])
        self.assertEqual(d["attack"], [10, 20, 30])
        self.assertEqual(d["release"], [120, 150, 200])
        self.assertEqual(d["pregain"], [0.0, None])
        self.assertEqual(d["raw"]["pregain"], [4096, 0])
        self.assertEqual(d["rows"][7]["value"], "−∞ дБ")
        self.assertTrue(0 <= d["fc"] <= 20000)
        self.assertEqual(len(d["rows"]), 8)
        d0 = view.drc_data(_make_drc(on=1, fc=0, mode=0, p1=0, p2=0))
        self.assertEqual(d0["pregain"], [None, None])
        self.assertEqual(d0["rows"][6]["value"], "−∞ дБ")
        self.assertEqual(d0["rows"][7]["value"], "−∞ дБ")
        self.assertEqual(view.drc_data((1, 2, 3)), {})

    def test_hw_input_data_valid_and_short(self):
        blocks = {
            0x06: _pack_block(1, 0, 10, 2, 15, 9, 0, 1, 2),
            0x07: _pack_block(2, 0, 4092, 0, 5, 0, 1, 0, 0, 1),
            0x08: _pack_block(1, 100, 80, 10, 2, 0, 20, 30, 5, 100, 1, 40, 0, 10),
        }
        hw = view.hw_input_data(blocks)
        self.assertEqual(set(hw), {"pga1", "adc", "agc"})
        self.assertTrue(hw["pga1"]["mic1En"])
        self.assertEqual(hw["pga1"]["mic1Boost"], "+6 дБ")
        self.assertIsNotNone(hw["pga1"]["mic1GainDb"])
        self.assertEqual(hw["pga1"]["mic2Boost"], "?(9)")
        self.assertEqual(hw["adc"]["hpf"], "40 Гц")
        self.assertAlmostEqual(hw["adc"]["volLDb"], -0.01, places=2)
        self.assertIsNone(hw["adc"]["volRDb"])
        self.assertTrue(hw["adc"]["dcBlocker"])
        self.assertTrue(hw["agc"]["enabled"])
        self.assertTrue(hw["agc"]["gateEn"])
        # Короткие и отсутствующие блоки не падают.
        self.assertEqual(view.hw_input_data(None), {})
        self.assertEqual(view.hw_input_data({0x06: b"\xff\x01\x00", 0x07: b"", 0x08: b"\xff\x00"}), {})

    def test_voice_fx_data_all_nodes_and_short(self):
        nodes = {
            0x85: (1, -55),
            0x87: (1, 120, 95),
            0x88: (0, 100, 100),
            0x89: (1, 4000, 1200, 220, 1, 400),
            0x8A: (1, 100, 45, 80, 60, 50, 0),
            0x8B: (1, 8000, 1, 20, 70, 65, 40, 50),
            0x83: (1, -12),
            0x84: (1, 1),
        }
        fx = view.voice_fx_data(nodes)
        self.assertEqual(fx["pitch"], {"on": True, "semitones": -5.5, "rawKey": -55})
        self.assertEqual(fx["vc"], {"on": True, "pitch": 120, "formant": 95})
        self.assertEqual(fx["vcpro"], {"on": False, "pitch": 100, "formant": 100})
        self.assertEqual(fx["echo"]["delay"], 220)
        self.assertTrue(fx["echo"]["direct"])
        self.assertEqual(fx["reverb"]["room"], 60)
        self.assertFalse(fx["reverb"]["mono"])
        self.assertEqual(fx["plate"]["predelay"], 20)
        self.assertEqual(fx["freqshift"], {"on": True, "delta": -12})
        self.assertEqual(fx["howling"], {"on": True, "mode": 1})
        self.assertEqual(view.voice_fx_data({0x85: (1,), 0x89: (1, 2, 3)}), {})

    def test_autotune_data_chromatic_and_short(self):
        chrom = view.autotune_data((1, ord("X"), ord("n"), 7))
        self.assertEqual(chrom["on"], True)
        self.assertEqual(chrom["keyCode"], "X")
        self.assertEqual(chrom["keyName"], "хроматический")
        self.assertEqual(chrom["snap"], "n")
        self.assertEqual(chrom["accuracy"], 7)
        self.assertEqual(chrom["scale"], "chromatic")
        c_key = view.autotune_data((0, ord("C"), ord("u"), 3))
        self.assertFalse(c_key["on"])
        self.assertEqual(c_key["keyCode"], "C")
        self.assertEqual(c_key["snap"], "u")
        self.assertEqual(c_key["scale"], "major")
        self.assertEqual(view.autotune_data((1, ord("C"))), {})

    def test_routing_data_and_drawer_dsp_integration(self):
        nodes = {
            W.VOICE_EQ: _make_eq(1, 256),
            W.GATE: (1, -4500, 2, 3, 120),
            W.MON_EQ: _make_eq(1, -256),
            W.REC_EQ: _make_eq(0, 0),
            W.DRC_MON: _make_drc(1, 1000, 1),
            W.DRC_REC: _make_drc(0, 2000, 0),
            W.MUSIC_EQ1: _make_eq(1, 0),
            W.MUSIC_EQ2: _make_eq(0, 512),
            W.MUSIC_GATE: (0, -5000, 2, 4, 150),
            W.DRC_MUSIC: _make_drc(1, 800, 1),
            W.AUTOTUNE: (1, ord("X"), ord("l"), 9),
            W.PITCH: (1, 45),
            0xA7: (1, 0, W.q12(0.0)),
            0xA8: (1, 0, W.q12(2.0)),
            0xA9: (1, 0, 0),
            0xAA: (1, 0, W.q12(-3.0)),
            0xAB: (1, 0, W.q12(6.0)),
            0xAC: (1, 0, W.q12(1.5)),
            0xAD: (1, 0, W.q12(0.0)),
            0xAE: (1, 0, W.q12(-1.0)),
            0xAF: (1, 0, W.q12(0.0)),
            0xB0: (1, 0, W.q12(5.0)),
        }
        blocks = {0x06: _pack_block(1, 0, 12, 1, 15, 0, 0, 0, 0)}
        dsp = view.drawer_dsp(reader_like(nodes=nodes), blocks=blocks)
        for key in ("eq", "gate", "gain", "monEq", "recEq", "drcMon", "drcRec",
                    "hwInput", "voiceFx", "autotune", "routing"):
            self.assertIn(key, dsp)
        self.assertEqual(dsp["monEq"]["pregainDb"], -1.0)
        self.assertEqual(dsp["recEq"]["pregainDb"], 0.0)
        self.assertEqual(dsp["autotune"]["keyCode"], "X")
        self.assertEqual(dsp["voiceFx"]["pitch"]["semitones"], 4.5)
        rt = dsp["routing"]
        self.assertEqual(len(rt["trims"]), 10)
        self.assertIsNone(rt["trims"]["monEcho"]["db"])
        self.assertEqual(rt["trims"]["monEcho"]["raw"], 0)
        self.assertAlmostEqual(rt["trims"]["usbMaster"]["db"], 5.0, places=1)
        self.assertEqual(rt["trims"]["usbMaster"]["hi"], W.TRIM_SAFE_DB[1])
        self.assertEqual(rt["trims"]["mic"]["hi"], W.TRIM_DB[1])
        self.assertIn("musicGate", rt)
        self.assertIn("musicEq1", rt)
        self.assertIn("musicEq2", rt)
        self.assertIn("drcMusic", rt)
        self.assertEqual(view.routing_data({0xA7: (1, 0)}), {})

    def test_dsp_metrics(self):
        body = b"\xff" + struct.pack("<HHBHH", 118, 148, 0, 200, 200)
        m = view.dsp_metrics(body)
        self.assertEqual(m, {"cpuPct": 74, "ramPct": 59, "ramKb": 118, "ramMaxKb": 200, "mcps": 148, "cpuMhz": 200})
        zero = view.dsp_metrics(b"\xff" + struct.pack("<HHBHH", 10, 20, 0, 0, 0))
        self.assertEqual(zero["cpuPct"], None)
        self.assertEqual(zero["ramPct"], None)
        for bad in (None, b"", b"\xff\x01\x02"):
            self.assertEqual(
                view.dsp_metrics(bad),
                {"cpuPct": None, "ramPct": None, "ramKb": None, "ramMaxKb": None, "mcps": None, "cpuMhz": None},
            )


if __name__ == "__main__":
    unittest.main()
