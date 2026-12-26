"""`sc3 install` / `sc3 uninstall`: ярлык, значки и автозапуск OpenSC3 для одного пользователя — без sudo.

Куда (XDG; $XDG_DATA_HOME — по умолчанию ~/.local/share, $XDG_CONFIG_HOME — ~/.config):

  applications/opensc3.desktop                            ярлык окна: data/opensc3.desktop, Exec — рабочий запуск
  icons/hicolor/scalable/apps/opensc3.svg                 значок приложения (data/opensc3.svg)
  icons/hicolor/{22x22,32x32}/status/opensc3-<сост.>.svg  значки трея (opensc3/app/icons/sc3-<сост.>-<px>.svg)
  $XDG_CONFIG_HOME/autostart/opensc3.desktop              только с --autostart: окно сразу в трей (--tray)

Значки трея — по соглашению Breeze: стиль current-color-scheme, классы ColorScheme-Text/NegativeText, без суффикса
-symbolic. Тема с FollowsColorScheme (Breeze) перекрашивает такие SVG под цвета панели, красное остаётся красным. Каждый
размер нарисован по своей пиксельной сетке (design/panel/icons/draw.py), поэтому — каталоги 22x22 и 32x32, а не
scalable: для других размеров тема берёт ближайший и рисует его вектором.

Что поставлено — манифест $XDG_DATA_HOME/opensc3/installed.json (путь → sha256 записанного). Чужое не трогаем: файл
с тем же именем, которого нет в манифесте или который изменён после установки, не перезаписывается и не удаляется.
Повторная установка приводит набор к нынешнему: своё неизменённое обновляет, лишнее из прошлого манифеста (например,
автозапуск, если теперь без --autostart) убирает. Кэши (mimeinfo.cache, icon-theme.cache) только обновляем, если они уже
есть: свой не заводим — устаревший кэш значков прячет от GTK чужие новые значки.

Правило udev сюда не входит (это /etc и sudo): `sc3 install` только проверяет его и печатает команды (cli.py).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

APP_ID = "opensc3"
PKG = Path(__file__).resolve().parent
ROOT = PKG.parent                                  # каталог с исходниками (git): data/, udev/
DESKTOP = ROOT / "data" / f"{APP_ID}.desktop"
APP_ICON = ROOT / "data" / f"{APP_ID}.svg"
DAEMON_UNIT = ROOT / "packaging" / "systemd" / "sc3d.service"
COMPLETIONS = ROOT / "completions"
COMPLETION_FILES = (
    ("sc3.fish", "config", Path("fish/completions/sc3.fish"), "автодополнение fish"),
    ("sc3.bash", "data", Path("bash-completion/completions/sc3"), "автодополнение bash"),
    ("_sc3", "data", Path("zsh/site-functions/_sc3"), "автодополнение zsh"),
)
TRAY_ICONS = PKG / "app" / "icons"                 # sc3-<состояние>-<px>.svg
TRAY_SIZES = (22, 32)
HEADER = "# Поставил `sc3 install` (OpenSC3); убрать — `sc3 uninstall`. Изменённый здесь файл они не трогают."
# Desktop Entry Spec, «The Exec key»: аргумент с этими знаками — в двойных кавычках
EXEC_RESERVED = frozenset(" \t\"'\\><~|&;$*?#()`")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
CACHES = (  # (подкаталог $XDG_DATA_HOME, файл кэша, программа, её ключи)
    ("applications", "mimeinfo.cache", "update-desktop-database", ("-q",)),
    ("icons/hicolor", "icon-theme.cache", "gtk-update-icon-cache", ("-q", "-f", "-t")),
)

Out = Callable[[str], None]


class InstallError(Exception):
    """Не из чего ставить, битый манифест, перевод строки в пути."""


@dataclass(frozen=True)
class Item:
    path: Path
    data: bytes
    what: str


@dataclass(frozen=True)
class Plan:
    items: tuple[Item, ...]
    manifest: Path
    roots: tuple[Path, ...]       # $XDG_DATA_HOME, $XDG_CONFIG_HOME: вне них ничего не пишем и не удаляем
    exec_line: str
    workdir: Path | None


def _xdg(env: Mapping[str, str], var: str, default: str) -> Path:
    value = env.get(var, "")
    if os.path.isabs(value):  # относительный путь спецификация велит не замечать
        return Path(value)
    return Path(env.get("HOME") or Path.home()) / default


def data_home(env: Mapping[str, str] = os.environ) -> Path:
    return _xdg(env, "XDG_DATA_HOME", ".local/share")


def config_home(env: Mapping[str, str] = os.environ) -> Path:
    return _xdg(env, "XDG_CONFIG_HOME", ".config")


def manifest_path(env: Mapping[str, str] = os.environ) -> Path:
    return data_home(env) / APP_ID / "installed.json"


def launcher(which: Callable[[str], str | None] = shutil.which,
             python: str = sys.executable) -> tuple[list[str], Path | None]:
    """Рабочий запуск окна и каталог для него: `opensc3` из PATH (пакет поставлен) — полным путём, чтобы не
    зависеть от PATH графического сеанса; иначе `python3 -m opensc3.app` из каталога с исходниками."""
    exe = which(APP_ID)
    if exe:
        return [os.path.abspath(exe)], None
    return [python or "python3", "-m", f"{APP_ID}.app"], ROOT


def daemon_launcher(which: Callable[[str], str | None] = shutil.which,
                    python: str = sys.executable) -> tuple[list[str], Path | None]:
    """Рабочий запуск службы `sc3d`: бинарник из PATH или `python3 -m opensc3.daemon` из исходников."""
    exe = which("sc3d")
    if exe:
        return [os.path.abspath(exe)], None
    return [python or "python3", "-m", f"{APP_ID}.daemon"], ROOT


def _systemd_exec_line(argv: list[str]) -> str:
    out = []
    for arg in argv:
        arg = _no_newline(arg).replace("%", "%%")
        if any(c in " \t\"'\\" for c in arg):
            arg = '"' + "".join("\\" + c if c in '"\\' else c for c in arg) + '"'
        out.append(arg)
    return " ".join(out)


def daemon_unit(template: str, exec_value: str, workdir: Path | None) -> str:
    """`packaging/systemd/sc3d.service` с рабочим `ExecStart=` (и `WorkingDirectory=` при запуске из исходников)."""
    out, seen, in_service = [HEADER], False, False
    for line in template.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_service = stripped == "[Service]"
            out.append(line)
            continue
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if in_service and key == "ExecStart":
            seen = True
            out.append("ExecStart=" + exec_value)
            if workdir is not None:
                out.append("WorkingDirectory=" + _no_newline(str(workdir)).replace("%", "%%"))
        elif in_service and key == "WorkingDirectory":
            continue
        else:
            out.append(line)
    if not seen:
        raise InstallError(f"в {DAEMON_UNIT} нет строки ExecStart=")
    return "\n".join(out) + "\n"


def _no_newline(s: str) -> str:
    if "\n" in s or "\r" in s:
        raise InstallError(f"перевод строки в пути — в .desktop его не записать: {s!r}")
    return s


def exec_line(argv: list[str]) -> str:
    """Значение Exec=: `%` удваивается, аргумент с пробелом или особым знаком — в "…" с `\\` перед " ` $ \\, затем
    экранирование строки .desktop (`\\` → `\\\\`)."""
    out = []
    for arg in argv:
        arg = _no_newline(arg).replace("%", "%%")
        if any(c in EXEC_RESERVED for c in arg):
            arg = '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'
        out.append(arg)
    return " ".join(out).replace("\\", "\\\\")


def desktop_entry(template: str, exec_value: str, workdir: Path | None, *, autostart: bool = False) -> str:
    """data/opensc3.desktop с рабочим Exec= (и Path=, если запуск из исходников). Автозапуск — с --tray и без
    StartupNotify: окна нет, курсор «занят» ждал бы его до тайм-аута."""
    out, seen, in_entry = [HEADER], False, False
    for line in template.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_entry = stripped == "[Desktop Entry]"
            out.append(line)
            continue
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if in_entry and key == "Exec":
            seen = True
            out.append("Exec=" + exec_value + (" --tray" if autostart else ""))
            if workdir is not None:
                out.append("Path=" + _no_newline(str(workdir)).replace("\\", "\\\\"))
        elif in_entry and (key in ("Path", "TryExec") or (autostart and key in ("StartupNotify", "X-KDE-StartupNotify"))):
            continue
        else:
            out.append(line)
    if not seen:
        raise InstallError(f"в {DESKTOP} нет строки Exec=")
    return "\n".join(out) + "\n"


def plan(*, autostart: bool = False, daemon: bool = False, completions: bool = False,
         env: Mapping[str, str] = os.environ, which: Callable[[str], str | None] = shutil.which,
         python: str = sys.executable) -> Plan:
    """Что и куда ставить. Ничего не пишет."""
    for src in (DESKTOP, APP_ICON):
        if not src.is_file():
            raise InstallError(f"нет {src}: sc3 install ставит из каталога с исходниками (git clone); "
                               "пакет (packaging/arch) ставит ярлык и значки сам")
    data, config = data_home(env), config_home(env)
    argv, workdir = launcher(which, python)
    ex = exec_line(argv)
    template = DESKTOP.read_text(encoding="utf-8")
    items = [Item(data / "applications" / f"{APP_ID}.desktop",
                  desktop_entry(template, ex, workdir).encode("utf-8"), "ярлык окна"),
             Item(data / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg",
                  APP_ICON.read_bytes(), "значок приложения")]
    for px in TRAY_SIZES:
        sources = sorted(TRAY_ICONS.glob(f"sc3-*-{px}.svg"))
        if not sources:
            raise InstallError(f"нет значков трея sc3-*-{px}.svg в {TRAY_ICONS}")
        for src in sources:
            state = src.name[len("sc3-"):-len(f"-{px}.svg")]
            items.append(Item(data / "icons" / "hicolor" / f"{px}x{px}" / "status" / f"{APP_ID}-{state}.svg",
                              src.read_bytes(), f"значок трея «{state}», {px} px"))
    if autostart:
        items.append(Item(config / "autostart" / f"{APP_ID}.desktop",
                          desktop_entry(template, ex, workdir, autostart=True).encode("utf-8"), "автозапуск в трей"))
    if daemon:
        if not DAEMON_UNIT.is_file():
            raise InstallError(f"нет шаблона службы {DAEMON_UNIT}")
        d_argv, d_workdir = daemon_launcher(which, python)
        d_exec = _systemd_exec_line(d_argv)
        d_text = daemon_unit(DAEMON_UNIT.read_text(encoding="utf-8"), d_exec, d_workdir)
        items.append(Item(config / "systemd" / "user" / "sc3d.service",
                          d_text.encode("utf-8"), "служба пользователя sc3d"))
    if completions:
        roots_map = {"config": config, "data": data}
        for src_name, root_key, dst_rel, label in COMPLETION_FILES:
            src = COMPLETIONS / src_name
            if not src.is_file():
                raise InstallError(f"нет файла автодополнения {src}")
            items.append(Item(roots_map[root_key] / dst_rel, src.read_bytes(), label))
    return Plan(tuple(items), manifest_path(env), (data, config), ex, workdir)


# --- файлы ------------------------------------------------------------------------------------------------------------

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _state(p: Path) -> str | None:
    """None — файла нет; sha256 — обычный файл; "!" — ссылка, каталог и прочее (не наше, с хешем не совпадёт)."""
    if not os.path.lexists(p):
        return None
    if p.is_symlink() or not p.is_file():
        return "!"
    return _sha(p.read_bytes())


def _inside(p: Path, roots: tuple[Path, ...]) -> bool:
    if not p.is_absolute() or ".." in p.parts:
        return False
    try:
        canon = p.parent.resolve(strict=False) / p.name
        return any(canon.is_relative_to(r.resolve(strict=False)) for r in roots)
    except OSError:
        return False


def read_manifest(path: Path) -> dict:
    """{"files": {путь: sha256}, "dirs": [созданные нами каталоги]}; нет файла — пустой."""
    if not os.path.lexists(path):
        return {"files": {}, "dirs": []}
    if path.is_symlink() or not path.is_file():
        raise InstallError(f"манифест {path} — не обычный файл (ссылка?): не трогаю")
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
        files, dirs = m["files"], m.get("dirs", [])
        if not isinstance(files, dict) or not isinstance(dirs, list):
            raise TypeError("files — не словарь или dirs — не список")
        for k, v in files.items():
            if not isinstance(k, str):
                raise TypeError(f"путь в files — не строка: {k!r}")
            if not isinstance(v, str) or not SHA256_RE.fullmatch(v):
                raise ValueError(f"плохой sha256 для {k!r}: {v!r}")
        for d in dirs:
            if not isinstance(d, str):
                raise TypeError(f"каталог в dirs — не строка: {d!r}")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise InstallError(f"манифест {path} не читается ({e}) — ничего не трогаю, разберись руками") from None
    return {"files": dict(files), "dirs": list(dirs)}


def _mkdirs(d: Path) -> set[str]:
    """Создать каталог; вернуть те, которых не было (их потом можно убрать, если опустеют)."""
    made, p = [], d
    while not p.exists():
        made.append(str(p))
        p = p.parent
    d.mkdir(parents=True, exist_ok=True)
    return set(made)


def _put(path: Path, data: bytes) -> set[str]:
    made = _mkdirs(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.{APP_ID}-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)  # атомарно: на месте либо старый файл, либо новый
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return made


def refresh_caches(data: Path, *, which: Callable[[str], str | None] = shutil.which,
                   run=subprocess.run, out: Out = print) -> None:
    """update-desktop-database / gtk-update-icon-cache — только для каталогов пользователя и только если кэш там уже
    есть (и есть сама программа). Plasma видит новые файлы и без них."""
    for sub, cache, tool, flags in CACHES:
        d = data / sub
        exe = which(tool)
        if exe is None or not (d / cache).is_file():
            continue
        try:
            ok = run([exe, *flags, str(d)], capture_output=True, timeout=60, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        out(f"  {'✓' if ok else '✗'} {tool} {d}")


def install(p: Plan, *, dry_run: bool = False, out: Out = print, which: Callable[[str], str | None] = shutil.which,
            run=subprocess.run) -> int:
    """Поставить по плану. Чужой файл на месте — отказ целиком, до первой записи (код 1)."""
    old = read_manifest(p.manifest)
    owned = old["files"]
    rows, foreign = [], []
    for it in p.items:
        if not _inside(it.path, p.roots):
            raise InstallError(f"{it.path} вне {', '.join(map(str, p.roots))}")
        cur = _state(it.path)
        if cur is None:
            rows.append(("+", it))
        elif cur == _sha(it.data):
            rows.append(("=", it))
        elif owned.get(str(it.path)) == cur:
            rows.append(("~", it))
        else:
            foreign.append(it)
    if foreign:
        for it in foreign:
            out(f"✗ {it.path} — чужой файл (нет в манифесте или изменён после установки): не трогаю")
        out("ничего не поставлено: убери или переименуй эти файлы и повтори sc3 install")
        return 1
    want = {str(it.path) for it in p.items}
    stale = [(Path(s), h) for s, h in owned.items() if s not in want]

    out(("сухой прогон — ничего не пишу. " if dry_run else "") + f"запуск окна: Exec={p.exec_line}"
        + (f"  (Path={p.workdir})" if p.workdir else ""))
    notes = {"+": "", "~": " (обновлён)", "=": " (без изменений)"}
    for mark, it in rows:
        out(f"  {mark} {it.path} — {it.what}{notes[mark]}")
    drop = []
    for path, h in stale:
        st = _state(path)
        if st is None:
            continue
        if not _inside(path, p.roots):
            out(f"  • {path} — из прошлой установки, вне {', '.join(map(str, p.roots))}: не трогаю (и забываю)")
        elif st == h:
            out(f"  - {path} — был в прошлой установке, теперь не ставится")
            drop.append(path)
        else:
            out(f"  • {path} — был в прошлой установке, изменён после неё: оставлен (и забыт)")
    keep_flags: list[str] = []
    if any(d.name == "sc3d.service" and d.parent.parts[-2:] == ("systemd", "user") for d in drop):
        keep_flags.append("--daemon")
    comp_tails = tuple(rel.parts for _, _, rel, _ in COMPLETION_FILES)
    if any(any(d.parts[-len(t):] == t for t in comp_tails) for d in drop):
        keep_flags.append("--completions")
    if any(d.name == f"{APP_ID}.desktop" and d.parent.name == "autostart" for d in drop):
        keep_flags.append("--autostart")
    if keep_flags:
        flags = " ".join(keep_flags)
        note = " (остановить службу: systemctl --user disable --now sc3d.service)" if "--daemon" in keep_flags else ""
        out(f"  ! внимание: ранее установленные компоненты будут удалены; чтобы сохранить, добавь {flags}{note}")
    out(f"  манифест: {p.manifest}")
    if dry_run:
        return 0

    made = set(old["dirs"]) | _mkdirs(p.manifest.parent)
    for mark, it in rows:
        if mark != "=":
            made |= _put(it.path, it.data)
    for path in drop:
        path.unlink()
    manifest = {"app": APP_ID, "version": 1, "exec": p.exec_line,
                "files": {str(it.path): _sha(it.data) for it in p.items},
                "dirs": sorted(d for d in made if Path(d).is_dir())}
    _put(p.manifest, (json.dumps(manifest, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
    if any(mark != "=" for mark, _ in rows) or drop:
        refresh_caches(p.roots[0], which=which, run=run, out=out)
    return 0


def uninstall(manifest: Path, *, env: Mapping[str, str] = os.environ, dry_run: bool = False, out: Out = print,
              which: Callable[[str], str | None] = shutil.which, run=subprocess.run) -> int:
    """Убрать ровно поставленное по манифесту и только неизменённое; созданные нами каталоги — если опустели."""
    if not os.path.lexists(manifest):
        out(f"убирать нечего: нет манифеста {manifest} (sc3 install не запускался или всё уже убрано)")
        return 0
    if manifest.is_symlink() or not manifest.is_file():
        raise InstallError(f"манифест {manifest} — не обычный файл (ссылка?): не трогаю")
    m = read_manifest(manifest)
    roots = (data_home(env), config_home(env))
    out(("сухой прогон — ничего не удаляю. " if dry_run else "") + f"по манифесту {manifest}:")
    gone = []
    for s, h in m["files"].items():
        path, st = Path(s), _state(Path(s))
        if not _inside(path, roots):
            out(f"  • {path} — вне {', '.join(map(str, roots))}: не трогаю")
        elif st is None:
            out(f"  · {path} — уже нет")
        elif st == h:
            out(f"  - {path}")
            gone.append(path)
        else:
            out(f"  • {path} — изменён после установки: оставлен")
    if dry_run:
        return 0
    for path in gone:
        path.unlink()
    if not manifest.is_symlink() and manifest.is_file():
        manifest.unlink()
    for d in sorted(m["dirs"], key=lambda x: len(Path(x).parts), reverse=True):
        if _inside(Path(d), roots):
            with contextlib.suppress(OSError):  # только пустой: rmdir не удаляет каталог с чужими файлами
                Path(d).rmdir()
    if gone:
        refresh_caches(roots[0], which=which, run=run, out=out)
    return 0
