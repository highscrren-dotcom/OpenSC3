#!/usr/bin/env python3
"""Read-only инспектор контейнера .MVA и помощник дизассемблирования NDS32 (Track 3).

Устройство не трогает, прошивку не меняет и не выводит проприетарных имён узлов или строк
(DECISIONS.md, решение 5). Выводит только структурные метаданные контейнера: magic, чип,
записи TLV, flash_base, размеры, CRC16/XMODEM и SHA-256.

Использование:
  python3 -I -B research/fw-inspect.py firmware/HJ_SK_E08_20230421_V22_0x0209_189.MVA
  python3 -I -B research/fw-inspect.py --disasm /путь/к/plain.bin [--start 0 --stop 0x200]
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path

STOCK_V22_SHA256 = "01a282431c3d82ffd64aa7095f8e151893f459094e2c5ee08010dba430cffcdd"
RECORD_NAMES = {1: "META", 2: "CODE", 3: "TABLE", 4: "CONST"}


def _build_xmodem_table() -> tuple[int, ...]:
    table = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
        table.append(c)
    return tuple(table)


_CRC_TABLE = _build_xmodem_table()


def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) ^ _CRC_TABLE[((crc >> 8) ^ b) & 0xFF]) & 0xFFFF
    return crc


def count_mvub_entries(mvub: bytes) -> int | None:
    """Подсчёт записей MVUB по длине таблицы (без печати имён ресурсов)."""
    if len(mvub) < 12 or mvub[:4] != b"MVUB":
        return None
    # Ищем таблицу заголовков только по числовым смещениям/размерам, без вывода текста.
    pos = mvub.find(b"MP3")
    if pos == -1:
        return None
    return mvub.count(b"ID3") or None


def inspect_mva(path: Path) -> int:
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    print(f"file: {path.name}")
    print(f"size: {len(data)} bytes ({len(data) / 1024:.1f} KiB)")
    print(f"sha256: {sha}")
    print(f"stock_v22_match: {sha == STOCK_V22_SHA256}")

    if len(data) < 9 or data[:2] != b"MV":
        print("ERROR: unexpected magic (expected 'MV')", file=sys.stderr)
        return 1

    chip, gen, nrecs = struct.unpack_from("<BBB", data, 2)
    print(f"header: magic=MV chip={chip:#04x} gen={gen:#04x} records={nrecs}")

    off = 5
    code_end = None
    const_start = None
    for idx in range(nrecs):
        if off + 5 > len(data) - 4:
            print(f"ERROR: truncated TLV header at {off:#x}", file=sys.stderr)
            return 1
        rtype, rlen = struct.unpack_from("<BI", data, off)
        body_off = off + 5
        if body_off + rlen > len(data) - 4:
            print(f"ERROR: truncated TLV body at {off:#x} (len={rlen})", file=sys.stderr)
            return 1
        body = data[body_off: body_off + rlen]
        label = RECORD_NAMES.get(rtype, f"TYPE_{rtype}")
        extra = ""
        if rtype in (2, 4) and rlen >= 4:
            flash_base = struct.unpack_from("<I", body, 0)[0]
            payload_len = rlen - 4
            extra = f" flash_base={flash_base:#010x} payload={payload_len} end={flash_base + payload_len:#010x}"
            if rtype == 2:
                code_end = flash_base + payload_len
            elif rtype == 4:
                const_start = flash_base
                has_mvub = body[4:8] == b"MVUB"
                extra += f" mvub={has_mvub}"
                if has_mvub:
                    # Подсчёт валидных кадров заголовка MVUB не нужен — только байтовая длина.
                    mp3_magic = body.count(b"\xff\xfd") + body.count(b"\xff\xfb")
                    extra += f" approx_mp3_sync={mp3_magic}"
        print(f"  [{idx}] off={off:#08x} type={rtype} ({label:<5}) len={rlen:>9}{extra}")
        off = body_off + rlen

    if off != len(data) - 4:
        print(f"WARNING: trailing bytes before CRC: {len(data) - 4 - off}")

    stored_crc = struct.unpack_from("<I", data, len(data) - 4)[0]
    calc_crc = crc16_xmodem(data[:-4])
    print(f"crc16_xmodem: stored={stored_crc:#06x} computed={calc_crc:#06x} ok={stored_crc == calc_crc}")

    if code_end is not None and const_start is not None:
        gap = const_start - code_end
        print(f"layout: code_end={code_end:#010x} const_start={const_start:#010x} gap={gap} bytes")
        if const_start + (len(data) - 4) > 0:
            sip_2mb = 2 * 1024 * 1024
            print(f"sip_2mb_headroom_after_code_gap: {sip_2mb - const_start} bytes total for const+data")

    print("\nNote: full firmware analysis requires local disassembly (outside git).")
    print("Install NDS32 binutils (fish): sudo pacman -S nds32le-elf-binutils")
    print("Check BP1048B2 PCB before ANY flashing (main 16 Mbit flash may be internal SiP).")
    return 0 if stored_crc == calc_crc else 1


def disasm_plain(path: Path, start: int, stop: int | None) -> int:
    objdump = shutil.which("nds32le-elf-objdump")
    if objdump is None:
        print("nds32le-elf-objdump не найден. Установите в fish:")
        print("  sudo pacman -S nds32le-elf-binutils")
        return 2
    if not path.is_file():
        print(f"ERROR: файл не найден: {path}", file=sys.stderr)
        return 1
    cmd = [objdump, "-D", "-b", "binary", "-m", "n1h", "-EB", f"--start-address={start:#x}"]
    if stop is not None:
        cmd.append(f"--stop-address={stop:#x}")
    cmd.append(str(path))
    print("running:", " ".join(cmd))
    res = subprocess.run(cmd, check=False)
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only инспектор .MVA и NDS32-дизассемблер")
    ap.add_argument("mva", nargs="?", type=Path, help="путь к .MVA")
    ap.add_argument("--disasm", type=Path, help="путь к локальному plain.bin для nds32le-elf-objdump")
    ap.add_argument("--start", type=lambda x: int(x, 0), default=0, help="начальное смещение (hex/dec)")
    ap.add_argument("--stop", type=lambda x: int(x, 0), default=0x200, help="конечное смещение (hex/dec)")
    args = ap.parse_args(argv)
    if args.disasm is not None:
        return disasm_plain(args.disasm, args.start, args.stop)
    if args.mva is None:
        ap.error("укажите путь к .MVA или --disasm <plain.bin>")
    return inspect_mva(args.mva)


if __name__ == "__main__":
    raise SystemExit(main())
