"""Тесты RTA-спектра (`opensc3/spectrum.py`) и PipeWire-потоков RTA/VoiceCheck."""
from __future__ import annotations

import math
import os
import struct
import threading
import time
import unittest

from opensc3 import pipewire as PW
from opensc3 import spectrum as SP


class SpectrumMath(unittest.TestCase):
    def test_sine_peaks_in_expected_log_bins(self):
        for freq_hz in (440.0, 2000.0):
            with self.subTest(freq=freq_hz):
                samples = [math.sin(2.0 * math.pi * freq_hz * i / SP.SAMPLE_RATE) for i in range(SP.FFT_SIZE)]
                bins = SP.compute_spectrum(samples, sample_rate=SP.SAMPLE_RATE, num_bins=SP.NUM_BINS)
                self.assertEqual(len(bins), SP.NUM_BINS)
                self.assertTrue(all(0.0 <= b <= 1.0 for b in bins))
                peak_idx = max(range(len(bins)), key=lambda i: bins[i])
                peak_freq = SP.BIN_FREQS[peak_idx]
                self.assertGreater(bins[peak_idx], 0.9)
                self.assertLess(abs(math.log2(peak_freq / freq_hz)), 0.35, f"peak={peak_freq:.1f}Hz")

    def test_edge_inputs_and_non_finite(self):
        self.assertEqual(SP.compute_spectrum([]), [0.0] * SP.NUM_BINS)
        self.assertEqual(SP.compute_spectrum([0.0] * SP.FFT_SIZE), [0.0] * SP.NUM_BINS)
        dirty = [math.nan, math.inf, -math.inf] * 10
        out = SP.compute_spectrum(dirty)
        self.assertEqual(len(out), SP.NUM_BINS)
        self.assertTrue(all(v == 0.0 for v in out))
        self.assertEqual(SP.compute_spectrum([0.1, 0.2], num_bins=0), [])

    def test_smoothing_attack_and_decay(self):
        initial = SP.smooth_bins(None, [0.8, 0.2])
        self.assertEqual(initial, [0.8, 0.2])
        rising = SP.smooth_bins([0.0, 1.0], [1.0, 0.0], attack=0.75, decay=0.25)
        self.assertAlmostEqual(rising[0], 0.75)
        self.assertAlmostEqual(rising[1], 0.75)
        clamped = SP.smooth_bins([0.5, math.nan], [2.0, -1.0])
        self.assertTrue(0.0 <= clamped[0] <= 1.0)
        self.assertEqual(clamped[1], 0.0)


class _FakePipeProc:
    def __init__(self, payload: bytes = b"") -> None:
        r_fd, w_fd = os.pipe()
        if payload:
            # Write in a thread if larger than pipe buffer
            def _writer() -> None:
                try:
                    pos = 0
                    while pos < len(payload):
                        n = os.write(w_fd, payload[pos: pos + 4096])
                        pos += n
                except OSError:
                    pass
                finally:
                    try:
                        os.close(w_fd)
                    except OSError:
                        pass

            self._writer_t = threading.Thread(target=_writer, daemon=True)
            self._writer_t.start()
        else:
            os.close(w_fd)
            os.close(r_fd)
            self._writer_t = None
            self.stdout = None
            self.stdin = _MemWriter()
            self._rc: int | None = None
            return
        self.stdout = os.fdopen(r_fd, "rb", buffering=0)
        self.stdin = _MemWriter()
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = -15

    def kill(self) -> None:
        self._rc = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._writer_t is not None:
            self._writer_t.join(timeout=1.0)
        self._rc = 0 if self._rc is None else self._rc
        return self._rc


class _MemWriter:
    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False

    def write(self, chunk: bytes) -> int:
        self.data.extend(chunk)
        return len(chunk)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class PipeWireCommandsAndWorkers(unittest.TestCase):
    def test_commands_safe_and_validate_target(self):
        scmd = PW.spectrum_cmd("alsa_input.sc3")
        self.assertEqual(scmd[-1], "-")
        self.assertIn("node.passive = true", scmd[-2])
        self.assertIn("node.dont-fallback = true", scmd[-2])
        self.assertIn("node.dont-reconnect = true", scmd[-2])

        rcmd = PW.voice_record_cmd("alsa_input.sc3")
        self.assertEqual(rcmd[-1], "-")
        self.assertIn("node.dont-fallback = true", rcmd[-2])
        self.assertIn("node.dont-reconnect = true", rcmd[-2])

        pcmd = PW.voice_play_cmd("alsa_output.sc3")
        self.assertEqual(pcmd[-1], "-")
        self.assertIn("node.dont-fallback = true", pcmd[-2])
        self.assertIn("--target", pcmd)

        pcmd_def = PW.voice_play_cmd()
        self.assertEqual(pcmd_def[-1], "-")
        self.assertNotIn("--target", pcmd_def)

        for bad in ("", "-bad", "a\nb", "a\x00b"):
            with self.subTest(bad=bad), self.assertRaises(PW.PipeWireError):
                PW.spectrum_cmd(bad)
            with self.subTest(bad=bad), self.assertRaises(PW.PipeWireError):
                PW.voice_record_cmd(bad)
            with self.subTest(bad=bad), self.assertRaises(PW.PipeWireError):
                PW.voice_play_cmd(bad)

    def test_spectrum_analyzer_reads_fake_stream(self):
        samples = [0.8 * math.sin(2.0 * math.pi * 1000.0 * i / PW.RTA_RATE) for i in range(SP.FFT_SIZE * 2)]
        raw = struct.pack(f"<{len(samples)}f", *samples)
        created: list[_FakePipeProc] = []

        def spawn(cmd, **kw):
            proc = _FakePipeProc(raw if not created else b"")
            created.append(proc)
            return proc

        rta = PW.SpectrumAnalyzer("alsa_input.sc3", spawn=spawn)
        rta.start()
        try:
            deadline = time.monotonic() + 2.0
            bins = None
            while time.monotonic() < deadline:
                bins = rta.bins()
                if bins is not None:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(bins)
            self.assertEqual(len(bins), 32)
            self.assertGreater(max(bins), 0.7)
        finally:
            rta.stop()
        self.assertIsNone(rta.bins())

    def test_voice_check_record_and_play_in_memory(self):
        rec_bytes = b"\x10\x00" * 4000
        procs: list[_FakePipeProc] = []

        def spawn(cmd, **kw):
            if "pw-record" in cmd:
                proc = _FakePipeProc(rec_bytes)
            else:
                proc = _FakePipeProc()
            procs.append(proc)
            return proc

        vc = PW.VoiceCheck("alsa_input.sc3", "alsa_output.sc3", max_seconds=0.5, spawn=spawn)
        # Cannot play before recording
        vc.start_play()
        st, _prog, has_clip, err = vc.status()
        self.assertEqual(st, "idle")
        self.assertFalse(has_clip)
        self.assertTrue(err)

        vc.start_record()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st, _prog, has_clip, _err = vc.status()
            if st == "idle" and has_clip:
                break
            time.sleep(0.02)
        self.assertEqual(vc.status()[0], "idle")
        self.assertTrue(vc.status()[2])

        vc.start_play()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if vc.status()[0] == "idle":
                break
            time.sleep(0.02)
        self.assertEqual(bytes(procs[-1].stdin.data), rec_bytes)
        self.assertTrue(procs[-1].stdin.closed)
        vc.stop()

    def test_voice_check_play_waits_for_drain_without_terminate(self):
        rec_bytes = b"\x05\x00" * 2000

        class _TimedWriter(_MemWriter):
            def __init__(self, on_close) -> None:
                super().__init__()
                self._on_close = on_close

            def close(self) -> None:
                super().close()
                self._on_close()

        class _DrainingPlayProc:
            def __init__(self) -> None:
                self.close_time: float | None = None
                self.exit_seen_at: float | None = None
                self.terminated = False
                self.killed = False
                self._rc: int | None = None
                self.stdin = _TimedWriter(self._on_stdin_close)

            def _on_stdin_close(self) -> None:
                if self.close_time is None:
                    self.close_time = time.monotonic()

            def poll(self) -> int | None:
                if self._rc is not None:
                    return self._rc
                if self.close_time is not None and time.monotonic() - self.close_time >= 0.15:
                    self._rc = 0
                    self.exit_seen_at = time.monotonic()
                return self._rc

            def terminate(self) -> None:
                self.terminated = True
                self._rc = -15

            def kill(self) -> None:
                self.killed = True
                self._rc = -9

            def wait(self, timeout: float | None = None) -> int:
                return 0 if self._rc is None else self._rc

        play_proc = _DrainingPlayProc()

        def spawn(cmd, **kw):
            return _FakePipeProc(rec_bytes) if "pw-record" in cmd else play_proc

        vc = PW.VoiceCheck("alsa_input.sc3", "alsa_output.sc3", max_seconds=0.5, spawn=spawn)
        vc.start_record()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st, _prog, has_clip, _err = vc.status()
            if st == "idle" and has_clip:
                break
            time.sleep(0.02)
        self.assertTrue(vc.status()[2])

        vc.start_play()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if vc.status()[0] == "idle":
                break
            time.sleep(0.02)
        self.assertEqual(vc.status()[0], "idle")
        self.assertEqual(bytes(play_proc.stdin.data), rec_bytes)
        self.assertTrue(play_proc.stdin.closed)
        self.assertIsNotNone(play_proc.close_time)
        self.assertIsNotNone(play_proc.exit_seen_at)
        self.assertGreaterEqual(play_proc.exit_seen_at - play_proc.close_time, 0.15)
        self.assertFalse(play_proc.terminated)
        self.assertFalse(play_proc.killed)
        vc.stop()


if __name__ == "__main__":
    unittest.main()
