#!/usr/bin/env python
#
# DCTL Report - part of ResolveConformTools
# Copyright (C) 2026 Maris Polis - marispolis.com
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""
DCTL Report
===========
Version: 1.5

Scans the currently-open DaVinci Resolve project (or an offline .drp / .drt
file) for every LUT, DCTL (including encrypted .dctle and recursive #include
headers), and OFX plugin reference it uses, resolves each reference against
Resolve's standard LUT roots and any custom directories configured in
Preferences > General > LUT Locations, and produces a consolidated report.

Requirements:
  - Resolve 18+ (PySide6 bundled with Resolve 19+)
  - zstandard (or Python 3.14+ stdlib compression.zstd, or pyzstd)
"""

from __future__ import annotations

import csv
import datetime
import glob
import html
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Optional

_PYSIDE6_ERROR = None
try:
    from PySide6.QtCore import QEventLoop, Qt
    from PySide6.QtGui import QAction, QColor
    from PySide6.QtWidgets import (
        QAbstractItemView, QApplication, QButtonGroup, QComboBox, QDialog,
        QFileDialog, QFrame, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
        QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
        QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QTableWidget,
        QTableWidgetItem, QVBoxLayout,
    )
except ImportError as _exc:  # pragma: no cover - headless test / pre-19 guard
    _PYSIDE6_ERROR = _exc


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

def _default_resolve_roots() -> dict:
    appdata = os.environ.get("APPDATA", "") or os.path.join(
        os.path.expanduser("~"), "AppData", "Roaming")
    programdata = os.environ.get("PROGRAMDATA", "")
    win = []
    if programdata:
        win.append(os.path.join(
            programdata, "Blackmagic Design", "DaVinci Resolve", "Support", "LUT"))
    if appdata:
        win.append(os.path.join(
            appdata, "Blackmagic Design", "DaVinci Resolve", "Support", "LUT"))
    return {
        "Windows": win,
        "Darwin": [
            "/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT",
            os.path.expanduser(
                "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT"),
        ],
        "Linux": [
            "/opt/resolve/LUT",
            "/home/resolve/LUT",
            os.path.expanduser("~/.local/share/DaVinciResolve/LUT"),
            os.path.expanduser("~/.local/share/DaVinci Resolve/LUT"),
        ],
    }


RESOLVE_ROOTS = _default_resolve_roots()

DCTL_EXTS = (".dctl", ".dctle")
LUT_EXTS = (
    ".cube", ".3dl", ".ilut", ".olut", ".davlut",
    ".vlt", ".clf", ".ctf", ".csp", ".mga", ".m3d",
)

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

# Legal path characters inside XML / protobuf (supports spaces, +, (), [], &, ', UTF-8)
_PATH_BYTE = rb"[^\x00-\x1f\x7f\"<>|?*]"
DCTL_RE = re.compile(
    _PATH_BYTE + rb"{1,240}\.(?:dctle|dctl)(?![A-Za-z0-9_.])",
    re.IGNORECASE,
)
LUT_RE = re.compile(
    _PATH_BYTE + rb"{1,240}\.(?:cube|3dl|ilut|olut|davlut|vlt|clf|ctf|csp|mga|m3d)(?![A-Za-z0-9_.])",
    re.IGNORECASE,
)
DCTL_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*"([^"]+)"', re.MULTILINE)

PLUGIN_KIND = "Plugin"
KIND_ORDER = {"DCTL": 0, "LUT": 1, "Plugin": 2}

OFX_CONTEXT_MARK = b"OfxImageEffectContext"
PLUGIN_ID_CHARS = (
    b"abcdefghijklmnopqrstuvwxyz"
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-:"
)
BUILTIN_PLUGIN_PREFIX = "com.blackmagicdesign."
BUILTIN_PLUGIN_NOTE = "built into Resolve"


DARK_STYLE = """
QDialog, QWidget {
    background-color: #2b2b2b;
    color: #cccccc;
    font-size: 12px;
}
QGroupBox {
    border: 1px solid #555555;
    border-radius: 3px;
    margin-top: 8px;
    padding-top: 14px;
    font-weight: bold;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 4px;
    color: #cccccc;
}
QLabel { color: #cccccc; }
QRadioButton { color: #cccccc; spacing: 6px; }
QRadioButton::indicator {
    width: 13px; height: 13px;
    border: 1px solid #555555; border-radius: 7px;
    background-color: #3a3a3a;
}
QRadioButton::indicator:checked {
    background-color: #2d89ef; border-color: #2d89ef;
}
QLineEdit, QComboBox {
    background-color: #1e1e1e;
    color: #cccccc;
    border: 1px solid #555555;
    border-radius: 3px;
    padding: 4px 6px;
}
QPushButton {
    padding: 5px 14px;
    background-color: #3a3a3a; color: #cccccc;
    border: 1px solid #555555; border-radius: 3px;
}
QPushButton:hover { background-color: #4a4a4a; border-color: #777777; }
QPushButton:pressed { background-color: #2a2a2a; }
QPushButton:disabled { background-color: #2d2d2d; color: #666666; border-color: #3a3a3a; }
QPushButton#Primary {
    background-color: #2d89ef; color: #ffffff; border-color: #2d89ef;
    font-weight: bold;
}
QPushButton#Primary:hover { background-color: #4a9ff5; }
QPushButton#Primary:pressed { background-color: #1e6bc5; }
QPushButton#Primary:disabled {
    background-color: #2d2d2d; color: #666666; border-color: #3a3a3a;
}
QListWidget, QPlainTextEdit, QTableWidget {
    background-color: #1e1e1e;
    alternate-background-color: #252525;
    border: 1px solid #555555;
    border-radius: 3px;
    color: #cccccc;
    selection-background-color: #2d89ef;
    gridline-color: #333333;
}
QHeaderView::section {
    background-color: #323232;
    color: #cccccc;
    padding: 4px 6px;
    border: 1px solid #444444;
    font-weight: bold;
}
QPlainTextEdit { font-family: Consolas, "Courier New", monospace; }
QProgressBar {
    border: 1px solid #555555;
    border-radius: 3px;
    background-color: #1e1e1e;
    color: #cccccc;
    text-align: center;
}
QProgressBar::chunk { background-color: #2d89ef; }
QFrame#Separator { background-color: #555555; max-height: 1px; }
"""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Reference:
    kind: str          # "LUT", "DCTL" or "Plugin"
    path: str          # stored path as it appears in the project (or OFX ID)
    source: str        # "DRP/<inner xml>" / "DRT/<file>" / "DCTL #include"
    timelines: list = field(default_factory=list)
    resolved: Optional[str] = None
    label: str = ""
    version: str = ""
    builtin: bool = False
    unknown: bool = False
    note: str = ""

    @property
    def missing(self) -> bool:
        return self.resolved is None and not self.unknown and not self.builtin

    @property
    def is_file(self) -> bool:
        return self.kind != PLUGIN_KIND

    @property
    def display(self) -> str:
        if self.is_file:
            return self.basename
        return f"{self.label} [{self.path}]" if self.label else self.path

    @property
    def basename(self) -> str:
        return os.path.basename(self.path.replace("\\", "/"))

    @property
    def norm_path(self) -> str:
        return self.path.replace("\\", "/").lower()


@dataclass
class ScanResult:
    refs: list = field(default_factory=list)
    timelines_scanned: list = field(default_factory=list)
    drp_path: str = ""
    errors: list = field(default_factory=list)
    plugin_cache: str = ""
    roots: list = field(default_factory=list)
    project_name: str = ""
    scan_mode: str = "DRP"
    timestamp: str = ""
    failed_bodies: int = 0

    @property
    def missing(self) -> list:
        return [r for r in self.refs if r.missing]

    @property
    def found(self) -> list:
        return [r for r in self.refs if not r.missing and not r.unknown]

    @property
    def unchecked(self) -> list:
        return [r for r in self.refs if r.unknown]

    @property
    def found_files(self) -> list:
        return [r for r in self.found if r.is_file]


# ---------------------------------------------------------------------------
# Resolve paths & LUT indexing
# ---------------------------------------------------------------------------

def _is_abs_any(sp: str) -> bool:
    """Return True if path is absolute on Windows, POSIX, or UNC."""
    if not sp:
        return False
    s = sp.replace("\\", "/")
    if s.startswith("/") or os.path.isabs(sp):
        return True
    if re.match(r"^[A-Za-z]:[/\\]?", sp):
        return True
    return False


def _has_filename_stem(path_str: str) -> bool:
    base = os.path.basename(path_str.replace("\\", "/"))
    stem, ext = os.path.splitext(base)
    return bool(stem and ext)


def _resolve_config_paths() -> list:
    """Return plausible paths to Resolve's config.dat per OS."""
    system = platform.system()
    out = []
    env_cfg = os.environ.get("BMD_RESOLVE_CONFIG_DIR", "").strip()
    if env_cfg:
        out.append(os.path.join(env_cfg, "config.dat"))
    if system == "Windows":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            out.append(os.path.join(
                appdata, "Blackmagic Design", "DaVinci Resolve",
                "Preferences", "config.dat"))
    elif system == "Darwin":
        out.append(os.path.expanduser(
            "~/Library/Application Support/Blackmagic Design/"
            "DaVinci Resolve/config.dat"))
        out.append(os.path.expanduser(
            "~/Library/Preferences/Blackmagic Design/"
            "DaVinci Resolve/config.dat"))
    else:  # Linux
        out.append(os.path.expanduser("~/.local/share/DaVinciResolve/configs/config.dat"))
        out.append("/opt/resolve/configs/config.dat")
        out.append("/home/resolve/configs/config.dat")
        out.append(os.path.expanduser("~/.local/share/DaVinci Resolve/config.dat"))
        out.append(os.path.expanduser("~/.config/Blackmagic Design/DaVinci Resolve/config.dat"))
    return [p for p in out if p]


def _get_custom_lut_paths_from_config() -> list:
    """Parse Resolve's config.dat for user-configured LUT Locations."""
    found = []
    for cfg in _resolve_config_paths():
        if not os.path.isfile(cfg):
            continue
        try:
            with open(cfg, "rb") as f:
                raw = f.read()
        except Exception:
            continue
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            try:
                text = raw.decode("cp1252", errors="strict")
            except UnicodeDecodeError:
                text = raw.decode("latin-1", errors="replace")

        count_m = re.search(r"^\s*Custom\.LUT\.Path\.Count\s*=\s*(\d+)\s*$",
                            text, re.MULTILINE)
        max_count = int(count_m.group(1)) if count_m else None
        if max_count == 0:
            break

        pat = re.compile(
            r"^\s*Custom\.LUT\.Path\.(\d+)\s*=\s*(.+?)\s*$",
            re.MULTILINE,
        )
        entries = {}
        for m in pat.finditer(text):
            idx = int(m.group(1))
            if max_count is not None and idx > max_count:
                continue
            val = m.group(2).strip().strip('"')
            if val:
                entries[idx] = val
        for _, v in sorted(entries.items()):
            found.append(v)
        if entries or max_count is not None:
            break
    return found


def _get_preferences_lut_roots() -> list:
    """Return LUT directories from Fusion path-map ('Global.Paths.Map.LUTs')."""
    try:
        resolve_app = _get_resolve()
        if resolve_app is None:
            return []
        fusion = resolve_app.Fusion()
        if fusion is None:
            return []

        pm_obj = None
        try:
            pm_obj = fusion.GetPrefs("Global.Paths.Map")
        except Exception:
            pass

        pm_dict = {}
        if isinstance(pm_obj, dict):
            pm_dict = pm_obj
        elif pm_obj is not None:
            for attr in ("items", "GetItems", "AsTable"):
                try:
                    fn = getattr(pm_obj, attr, None)
                    if callable(fn):
                        data = fn()
                        if isinstance(data, dict):
                            pm_dict = data
                            break
                        if hasattr(data, "items"):
                            pm_dict = dict(data.items())
                            break
                except Exception:
                    pass
            if not pm_dict:
                try:
                    pm_dict = dict(pm_obj)
                except Exception:
                    pm_dict = {}

        entry = ""
        for key in ("LUTs", "LUTs:", "LUT", "LUT:"):
            v = pm_dict.get(key)
            if v:
                entry = v
                break

        if not entry:
            for direct in ("Global.Paths.Map.LUTs", "Global.Paths.Map.LUTs:", "Paths.Map.LUTs"):
                try:
                    v = fusion.GetPrefs(direct)
                except Exception:
                    v = None
                if v:
                    entry = v
                    break

        if not entry:
            return []

        if isinstance(entry, dict):
            parts = [str(v) for v in entry.values() if v]
        elif isinstance(entry, (list, tuple)):
            parts = [str(v) for v in entry if v]
        else:
            parts = [p for p in str(entry).split(";")]

        out = []
        for part in parts:
            p = part.strip().strip('"')
            if not p:
                continue
            p = os.path.normpath(os.path.expandvars(os.path.expanduser(p)))
            out.append(p)
        return out
    except Exception as exc:
        print(f"[DCTL Report] Could not read Preferences LUT locations: {exc}",
              file=sys.stderr)
        return []


def get_roots() -> list:
    roots = []
    seen = set()

    def _add(extra: str) -> None:
        if not extra:
            return
        # Skip Fusion logical-path tokens like "UserPaths:LUTs", "UserPaths:/LUTs",
        # "AllData:", "My_Map:foo" (Windows drive letters are strictly 1 letter: X:\).
        if re.match(r"^[A-Za-z][A-Za-z0-9_]+:", extra):
            return
        p = os.path.normpath(os.path.expandvars(os.path.expanduser(extra)))
        key = os.path.normcase(p)
        if key in seen:
            return
        seen.add(key)
        roots.append(p)

    env_lut = os.environ.get("BMD_RESOLVE_LUT_DIR", "").strip()
    if env_lut:
        for part in env_lut.split(os.pathsep):
            _add(part)
    env_sup = os.environ.get("BMD_RESOLVE_SUPPORT_DIR", "").strip()
    if env_sup:
        _add(os.path.join(env_sup, "LUT"))

    for r in RESOLVE_ROOTS.get(platform.system(), []):
        _add(r)
    for extra in _get_custom_lut_paths_from_config():
        _add(extra)
    for extra in _get_preferences_lut_roots():
        _add(extra)
    return roots


def build_lut_index(roots: list) -> dict:
    """Walk all existing roots once (following symlinks safely) and build lookup maps."""
    exact_rel: dict[str, str] = {}
    basename_map: dict[str, list[str]] = {}
    visited_dirs: set[tuple[int, int]] = set()

    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        root_norm = os.path.normpath(root)
        for dirpath, dirnames, filenames in os.walk(root_norm, followlinks=True):
            try:
                st = os.stat(dirpath)
                dir_id = (st.st_dev, st.st_ino)
                if dir_id in visited_dirs and dir_id != (0, 0):
                    dirnames[:] = []
                    continue
                visited_dirs.add(dir_id)
            except OSError:
                pass
            # Prune symlink loops
            kept_dirs = []
            for d in dirnames:
                sub = os.path.join(dirpath, d)
                try:
                    st = os.stat(sub)
                    if (st.st_dev, st.st_ino) != (0, 0) and (st.st_dev, st.st_ino) in visited_dirs:
                        continue
                except OSError:
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs

            for fn in filenames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, root_norm).replace("\\", "/").lower()
                exact_rel.setdefault(rel, full)
                basename_map.setdefault(fn.lower(), []).append(full)

    return {"exact_rel": exact_rel, "basename": basename_map}


def resolve_reference(stored_path: str, roots: list, index: Optional[dict] = None,
                      note_out: Optional[list] = None) -> Optional[str]:
    """Resolve a stored LUT/DCTL reference against disk and LUT roots.

    Checks exact absolute path first, then exact relative path across ALL roots,
    and finally basename across all roots. If matched only by basename when a
    subfolder was specified, appends a diagnostic note to `note_out` (if given).
    """
    if not stored_path:
        return None
    sp = stored_path.strip().strip('"').replace("\\", "/")
    if not sp:
        return None
    if os.path.isabs(sp) and os.path.isfile(sp):
        return sp

    if index is None:
        index = build_lut_index(roots)

    base = os.path.basename(sp)
    rel_clean = sp.lstrip("/")

    # Strip Windows drive prefix if checking a cross-platform Windows path
    if re.match(r"^[A-Za-z]:/", rel_clean):
        rel_clean = rel_clean[3:]

    # 1. Exact relative path across ALL roots first
    if not _is_abs_any(sp):
        hit = index["exact_rel"].get(rel_clean.lower())
        if hit and os.path.isfile(hit):
            return hit

    # 2. Basename fallback across roots
    candidates = index["basename"].get(base.lower()) or []
    for cand in candidates:
        if os.path.isfile(cand):
            if "/" in rel_clean and note_out is not None:
                note_out.append("matched by filename in a different subfolder")
            return cand
    return None


def find_dctl_includes(dctl_path: str, roots: list,
                       index: Optional[dict] = None) -> list:
    """Recursively discover local `#include "..."` headers used by a DCTL file.

    Returns list of `(stored_include, resolved_path_or_None, parent_dctl_path)`.
    """
    if index is None:
        index = build_lut_index(roots)
    results = []
    seen_files: set[str] = set()

    def _walk(file_path: str):
        real = os.path.normcase(os.path.realpath(file_path))
        if real in seen_files:
            return
        seen_files.add(real)
        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                src = f.read(512 * 1024)
        except OSError:
            return
        parent_dir = os.path.dirname(file_path)
        for m in DCTL_INCLUDE_RE.finditer(src):
            inc = m.group(1).strip()
            if not inc:
                continue
            inc_norm = inc.replace("\\", "/")
            # Check relative to the including DCTL's directory first
            local_cand = os.path.normpath(os.path.join(parent_dir, inc_norm))
            resolved = local_cand if os.path.isfile(local_cand) else resolve_reference(inc_norm, roots, index=index)
            results.append((inc, resolved, file_path))
            if resolved and os.path.isfile(resolved):
                _walk(resolved)

    if dctl_path and os.path.isfile(dctl_path):
        _walk(dctl_path)
    return results


# ---------------------------------------------------------------------------
# Decompression & extraction
# ---------------------------------------------------------------------------

def _make_decompressor(zstd_module):
    if zstd_module is None:
        return None
    cls = getattr(zstd_module, "ZstdDecompressor", None)
    if callable(cls):
        return cls()
    return zstd_module


def _decompress_zstd(payload: bytes, dctx) -> Optional[bytes]:
    if dctx is None:
        return None
    # python-zstandard ZstdDecompressor
    if hasattr(dctx, "stream_reader"):
        try:
            with dctx.stream_reader(payload) as reader:
                chunks = []
                total = 0
                limit = 128 * 1024 * 1024
                while True:
                    chunk = reader.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        raise MemoryError("Body exceeds 128 MB cap")
                    chunks.append(chunk)
                return b"".join(chunks)
        except Exception:
            if hasattr(dctx, "decompress"):
                try:
                    return dctx.decompress(payload, max_output_size=128 * 1024 * 1024)
                except Exception:
                    return None
            return None
    # Python 3.14 compression.zstd / pyzstd module-level decompress
    fn = getattr(dctx, "decompress", None)
    if callable(fn):
        try:
            return fn(payload)
        except Exception:
            return None
    return None


def _decompress_body(hex_text: str, zstd_module, dctx=None) -> Optional[bytes]:
    cleaned = "".join(hex_text.split())
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        return None
    off = raw.find(ZSTD_MAGIC)
    if off < 0 or off > 4:
        return None
    payload = raw[off:]
    if dctx is None:
        dctx = _make_decompressor(zstd_module)
    return _decompress_zstd(payload, dctx)


def scan_plugin_ids(data: bytes) -> list:
    """Return the OFX plugin identifiers named in decompressed body bytes."""
    out = []
    seen = set()
    pos = 0
    mark_len = len(OFX_CONTEXT_MARK)
    while True:
        pos = data.find(OFX_CONTEXT_MARK, pos)
        if pos < 0:
            break
        end = data.rfind(b"\n", max(0, pos - 24), pos)
        pos += mark_len
        if end <= 0:
            continue
        start = end
        while start > 0 and end - start < 240 and data[start - 1] in PLUGIN_ID_CHARS:
            start -= 1
        if end - start < 3:
            continue

        ident = None
        # 1. Exact 1-byte length prefix immediately before `start`
        if start > 0 and data[start - 1] == end - start:
            ident = data[start:end]
        # 2. Printable 1-byte length prefix swallowed as first byte at `start`
        elif start + 1 < end - 2 and data[start] == end - (start + 1):
            ident = data[start + 1:end]
        # 3. 2-byte varint length prefix (128+ char IDs)
        elif (start >= 2 and (data[start - 2] & 0x80)
              and ((data[start - 2] & 0x7F) | (data[start - 1] << 7)) == (end - start)):
            ident = data[start:end]
        # 4. Unframed fallback: require a separator (dot or colon)
        if ident is None:
            ident = data[start:end]
            if b"." not in ident and b":" not in ident:
                continue

        text = ident.decode("ascii", "replace").strip(".-:")
        if len(text) < 3 or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append(text)
    return out


# ---------------------------------------------------------------------------
# OFX Plugin Cache
# ---------------------------------------------------------------------------

def _cache_version_key(path: str) -> tuple:
    name = os.path.basename(path)
    # Prefer canonical OFXPluginCacheV<N>.xml over backups like _backup.xml
    m = re.match(r"^OFXPluginCache(?:V(\d+))?\.xml$", name, re.IGNORECASE)
    if m:
        ver = int(m.group(1)) if m.group(1) else 0
        return (1, ver, name.lower())
    m2 = re.search(r"V(\d+)", name, re.IGNORECASE)
    ver2 = int(m2.group(1)) if m2 else 0
    return (0, ver2, name.lower())


def ofx_plugin_cache_paths() -> list:
    """Candidate locations of Resolve's OFX plugin cache, per OS."""
    system = platform.system()
    dirs = []
    env_sup = os.environ.get("BMD_RESOLVE_SUPPORT_DIR", "").strip()
    if env_sup:
        dirs.append(env_sup)
    if system == "Windows":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            dirs.append(os.path.join(appdata, "Blackmagic Design",
                                     "DaVinci Resolve", "Support"))
    elif system == "Darwin":
        dirs.append(os.path.expanduser(
            "~/Library/Application Support/Blackmagic Design/DaVinci Resolve"))
        dirs.append(os.path.expanduser(
            "~/Library/Containers/com.blackmagic-design.DaVinciResolveAppStore/"
            "Data/Library/Application Support/Blackmagic Design/DaVinci Resolve"))
    else:
        dirs.append(os.path.expanduser("~/.local/share/DaVinciResolve"))
        dirs.append("/opt/resolve")
        dirs.append("/home/resolve")
        dirs.append(os.path.expanduser("~/.local/share/DaVinci Resolve"))

    out = []
    for d in dirs:
        if d:
            found = glob.glob(os.path.join(d, "OFXPluginCache*.xml"))
            found.sort(key=_cache_version_key, reverse=True)
            out.extend(found)
    return out


def _parse_bundle_et(bundle_xml: str):
    """Try parsing a single <bundle>...</bundle> via ElementTree; returns None if malformed."""
    try:
        elem = ET.fromstring(bundle_xml)
    except ET.ParseError:
        return None
    bin_el = elem.find("binary")
    bundle = (bin_el.get("bundle_path") or "") if bin_el is not None else ""
    binary = (bin_el.get("path") or "") if bin_el is not None else ""
    entries = []
    for pl in elem.findall("plugin"):
        name = (pl.get("name") or "").strip()
        if not name:
            continue
        major = pl.get("major_version") or ""
        minor = pl.get("minor_version") or ""
        version = f"{major}.{minor}" if (major and minor) else major
        label = ""
        group = ""
        api_props = pl.find("apiproperties")
        if api_props is not None:
            for prop in api_props.findall("property"):
                pname = prop.get("name") or ""
                val_el = prop.find("value")
                pval = (val_el.get("value") or "").strip() if val_el is not None else ""
                if pname == "OfxPropLabel":
                    label = pval
                elif pname == "OfxImageEffectPluginPropGrouping":
                    group = pval
        entries.append({
            "name": name,
            "label": label,
            "group": group,
            "version": version,
            "bundle": bundle,
        })
    return bundle, binary, entries


def parse_ofx_plugin_cache(text: str) -> dict:
    """Parse OFXPluginCacheV2.xml into {lower-cased id: [entry, ...]}."""
    plugins: dict[str, list] = {}
    for raw_chunk in re.split(r"<bundle\b[^>]*>", text)[1:]:
        end_idx = raw_chunk.find("</bundle>")
        inner = raw_chunk[:end_idx] if end_idx >= 0 else raw_chunk
        et_res = _parse_bundle_et(f"<bundle>{inner}</bundle>")
        if et_res is not None:
            _bundle, _binary, entries = et_res
            for e in entries:
                plugins.setdefault(e["name"].lower(), []).append(e)
            continue

        # Fallback regex path for malformed XML chunks
        m = re.search(r'<binary\b[^>]*\bbundle_path="([^"]*)"', inner)
        bundle = html.unescape(m.group(1)) if m else ""
        for part in re.split(r"<plugin\s+", inner)[1:]:
            head = part.split(">", 1)[0]
            m = re.search(r'\bname="([^"]*)"', head)
            if not m or not m.group(1):
                continue
            name = html.unescape(m.group(1))
            major = re.search(r'\bmajor_version="(\d+)"', head)
            minor = re.search(r'\bminor_version="(\d+)"', head)
            version = ""
            if major:
                version = major.group(1)
                if minor:
                    version += "." + minor.group(1)
            props = {}
            for prop_name in ("OfxPropLabel", "OfxImageEffectPluginPropGrouping"):
                pm = re.search(
                    r'<property\b[^>]*\bname="' + prop_name + r'"[^>]*>\s*'
                    r'<value\b[^>]*\bvalue="([^"]*)"', part)
                props[prop_name] = html.unescape(pm.group(1)).strip() if pm else ""
            plugins.setdefault(name.lower(), []).append({
                "name": name,
                "label": props["OfxPropLabel"],
                "group": props["OfxImageEffectPluginPropGrouping"],
                "version": version,
                "bundle": bundle,
            })
    return plugins


def parse_ofx_binary_paths(text: str) -> dict[str, str]:
    """Return {bundle_path: binary_path} from OFXPluginCache XML."""
    out: dict[str, str] = {}
    for m in re.finditer(r"<binary\b([^>]+)>", text):
        attrs = m.group(1)
        bm = re.search(r'\bbundle_path="([^"]*)"', attrs)
        pm = re.search(r'\bpath="([^"]*)"', attrs)
        if bm and pm:
            bp = html.unescape(bm.group(1))
            pp = html.unescape(pm.group(1))
            if bp and pp:
                out[bp] = pp
    return out


def load_live_effects_info(resolve_app):
    """Query Resolve.GetEffectsList() and IsStudio() when available (Resolve 21+).

    Returns (live_ids_lower_set, is_studio_bool_or_None).
    """
    if resolve_app is None:
        return None, None
    is_studio = None
    st_fn = getattr(resolve_app, "IsStudio", None)
    if callable(st_fn):
        try:
            is_studio = bool(st_fn())
        except Exception:
            is_studio = None
    fx_fn = getattr(resolve_app, "GetEffectsList", None)
    if not callable(fx_fn):
        return None, is_studio
    live_ids = set()
    found_any = False
    for media_type in ("video", "audio"):
        try:
            fx_list = fx_fn(media_type) or []
        except TypeError:
            try:
                fx_list = fx_fn() or []
            except Exception:
                fx_list = []
        except Exception:
            fx_list = []
        if fx_list:
            found_any = True
        for fx in fx_list:
            if isinstance(fx, dict):
                fid = str(fx.get("id") or "").strip().lower()
                if fid:
                    live_ids.add(fid)
    return (live_ids if found_any else None), is_studio


def validate_dctl_file(resolve_app, dctl_path: str) -> str:
    """Validate a standalone .dctl file via Resolve.ValidateDCTL() (Resolve 21+).

    Returns empty string on pass or unavailable, or an error/skip note.
    """
    if not resolve_app or not dctl_path:
        return ""
    if not dctl_path.lower().endswith(".dctl"):
        return ""
    validator = getattr(resolve_app, "ValidateDCTL", None)
    if not callable(validator):
        return ""
    try:
        with open(dctl_path, "r", encoding="utf-8", errors="replace") as f:
            source = f.read()
    except OSError as e:
        return f"could not read for compile check: {e}"
    if re.search(r'^\s*#\s*include\s*"[^"]+"', source, re.MULTILINE):
        return "skipped compile check (local #include)"
    try:
        err = validator(source)
    except Exception as e:
        return f"compile check error: {e}"
    if err:
        return f"DCTL compile error: {str(err).strip()}"
    return ""


def load_installed_plugins():
    """Return (plugins, cache_path, binary_paths); plugins is None when unavailable."""
    for path in ofx_plugin_cache_paths():
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception as e:
            print(f"[DCTL Report] Could not read {path}: {e}", file=sys.stderr)
            continue
        parsed = parse_ofx_plugin_cache(text)
        if parsed or "<cache" in text:
            return parsed, path, parse_ofx_binary_paths(text)
    return None, "", {}


def classify_plugin(plugin_id: str, installed, exists=None,
                    binary_paths: Optional[dict] = None,
                    live_effects: Optional[set] = None,
                    is_studio: Optional[bool] = None) -> dict:
    """Decide whether a plugin identifier is available on this machine."""
    if exists is None:
        exists = os.path.exists
    out = {"status": "missing", "bundle": "", "label": "", "version": "", "note": ""}
    low = plugin_id.lower()
    if low.startswith(BUILTIN_PLUGIN_PREFIX):
        out["status"] = "builtin"
        if live_effects is not None and low not in live_effects:
            out["status"] = "missing"
            if is_studio is False:
                out["note"] = "built-in ResolveFX unavailable (Resolve Free edition)"
            else:
                out["note"] = "built-in ResolveFX not loaded in current Resolve instance"
        elif is_studio is False:
            out["note"] = f"{BUILTIN_PLUGIN_NOTE} (Free edition)"
        else:
            out["note"] = BUILTIN_PLUGIN_NOTE
        return out
    if live_effects is not None and low in live_effects:
        out["status"] = "found"
        out["note"] = "verified loaded via Resolve GetEffectsList()"
        if installed:
            entries = installed.get(low) or []
            if entries:
                best = entries[-1]
                out["bundle"] = best.get("bundle", "")
                out["label"] = best.get("label", "")
                out["version"] = best.get("version", "")
        return out
    if installed is None:
        if live_effects is not None:
            out["status"] = "missing"
            out["note"] = "not loaded in Resolve GetEffectsList() (plugin cache not found)"
        else:
            out["status"] = "unknown"
            out["note"] = "Resolve's OFX plugin cache was not found"
        return out
    entries = installed.get(low) or []
    if not entries:
        return out

    def _entry_present(e) -> bool:
        b = e.get("bundle") or ""
        if not b or not exists(b):
            return False
        if binary_paths:
            bin_p = binary_paths.get(b)
            if bin_p and not exists(bin_p):
                return False
        return True

    present = [e for e in entries if _entry_present(e)]
    if present:
        best = max(present, key=lambda e: tuple(
            int(x) for x in e["version"].split(".") if x.isdigit()))
        out["status"] = "found"
    else:
        # Prefer an entry that actually carries a readable label when missing
        with_label = [e for e in entries if e.get("label")]
        best = with_label[-1] if with_label else entries[-1]
        bin_p = (binary_paths or {}).get(best.get("bundle", ""), "")
        if best.get("bundle") and exists(best["bundle"]) and bin_p and not exists(bin_p):
            out["note"] = f"bundle folder exists, but platform binary is missing at {bin_p}"
        else:
            out["note"] = ("registered with Resolve, but its bundle is no longer "
                           "at " + (best["bundle"] or "(unknown path)"))

    label = best["label"] or best["name"]
    if best["group"] and best["label"]:
        label = best["group"] + " / " + best["label"]
    out["bundle"] = best["bundle"]
    out["label"] = label
    out["version"] = best["version"]
    return out


def apply_plugin_status(ref, installed, binary_paths: Optional[dict] = None,
                        live_effects: Optional[set] = None,
                        is_studio: Optional[bool] = None) -> None:
    """Fill in a Plugin Reference from classify_plugin()."""
    info = classify_plugin(
        ref.path, installed, binary_paths=binary_paths,
        live_effects=live_effects, is_studio=is_studio)
    ref.builtin = info["status"] == "builtin"
    ref.unknown = info["status"] == "unknown"
    ref.resolved = info["bundle"] if info["status"] == "found" else None
    ref.label = info["label"]
    ref.version = info["version"]
    ref.note = info["note"]


def _strip_protobuf_prefix(data: bytes, match_start: int, match_end: int,
                           is_protobuf: bool) -> bytes:
    """Strip a protobuf length-prefix byte accidentally swallowed into a path match."""
    if not is_protobuf:
        return data[match_start:match_end]
    for k in (match_start, match_start + 1, match_start + 2):
        if k >= match_end - 2 or k <= 0:
            continue
        prev = data[k - 1]
        if prev < 0x20 or (prev & 0x07) == 2:
            if data[k] == match_end - (k + 1):
                return data[k + 1:match_end]
    return data[match_start:match_end]


def _scan_decompressed(data: bytes, source: str, is_protobuf: bool = True) -> list:
    """Extract LUT/DCTL/plugin refs from decompressed body or XML bytes."""
    out = []
    local_seen = set()

    def _clean(m) -> str:
        raw = _strip_protobuf_prefix(data, m.start(), m.end(), is_protobuf)
        s = raw.decode("utf-8", "replace").strip()
        if not is_protobuf:
            s = html.unescape(s).strip()
        return s

    for m in DCTL_RE.finditer(data):
        s = _clean(m)
        low = s.lower()
        if low.startswith("com.blackmagicdesign"):
            continue
        if not any(low.endswith(ext) for ext in DCTL_EXTS) or not _has_filename_stem(s):
            continue
        key = ("DCTL", s.replace("\\", "/").lower())
        if key in local_seen:
            continue
        local_seen.add(key)
        out.append(Reference("DCTL", s, source, []))

    for m in LUT_RE.finditer(data):
        s = _clean(m)
        low = s.lower()
        if not any(low.endswith(ext) for ext in LUT_EXTS) or not _has_filename_stem(s):
            continue
        key = ("LUT", s.replace("\\", "/").lower())
        if key in local_seen:
            continue
        local_seen.add(key)
        out.append(Reference("LUT", s, source, []))

    for ident in scan_plugin_ids(data):
        out.append(Reference(PLUGIN_KIND, ident, source, []))

    return out


# ---------------------------------------------------------------------------
# DRP / DRT scanning
# ---------------------------------------------------------------------------

def discard_work_dir(work_dir) -> None:
    if not work_dir:
        return
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
    except Exception as e:
        print(f"Could not remove temp export directory {work_dir}: {e}")


def export_project_drp(project_manager, project) -> Optional[str]:
    """Export current project to a short safe scratch .drp path."""
    try:
        name = project.GetName() or "project"
    except Exception:
        name = "project"
    work_dir = tempfile.mkdtemp(prefix="resolve_dctl_drp_")
    drp_path = os.path.join(work_dir, "project.drp")
    try:
        ok = project_manager.ExportProject(name, drp_path, False)
    except Exception as e:
        print(f"ExportProject raised: {e}")
        discard_work_dir(work_dir)
        return None
    if not ok or not os.path.isfile(drp_path):
        print(f"ExportProject returned {ok!r}, exists: {os.path.isfile(drp_path)}")
        discard_work_dir(work_dir)
        return None
    return drp_path


def _extract_bodies_from_text(text: str, dctx) -> tuple[list[bytes], int]:
    bodies = []
    failed = 0
    for body_text in re.findall(r"<Body>([^<]*)</Body>", text):
        d = _decompress_body(body_text, None, dctx=dctx)
        if d is None:
            failed += 1
        else:
            bodies.append(d)
    return bodies, failed


def _casefolded_haystacks(data: bytes) -> tuple[str, str, str]:
    """Return (utf8_cf, utf16_even_cf, utf16_odd_cf) without mutating UTF-16LE bytes."""
    u8 = data.decode("utf-8", "ignore").casefold()
    u16e = data.decode("utf-16-le", "ignore").casefold()
    u16o = data[1:].decode("utf-16-le", "ignore").casefold() if len(data) > 1 else ""
    return u8, u16e, u16o


def build_drp_uuid_map(index_streams: list[tuple[bytes, list[bytes]]],
                       seq_uuids: list[str],
                       all_timeline_names: list[str]) -> dict:
    """Pair SeqContainer UUIDs with timeline names using pre-decompressed index streams."""
    mapping: dict[str, str] = {}
    if not seq_uuids or not all_timeline_names:
        return mapping
    seq_uuid_bytes = [(u, u.encode("ascii")) for u in seq_uuids]
    name_cfs = [(n, n.casefold()) for n in all_timeline_names if n]
    candidates: dict[str, dict[str, int]] = {}

    def _scan_stream(data: bytes):
        data_low = data.lower()
        uuid_hits = []
        for u, ub in seq_uuid_bytes:
            start = 0
            while True:
                idx = data_low.find(ub, start)
                if idx < 0:
                    break
                uuid_hits.append((u, idx))
                start = idx + len(ub)
        if not uuid_hits:
            return
        u8, u16e, u16o = _casefolded_haystacks(data)
        matched_names = []
        for orig_name, ncf in name_cfs:
            if ncf in u8 or ncf in u16e or ncf in u16o:
                matched_names.append(orig_name)
        if not matched_names:
            return
        # Measure approximate byte positions for ASCII/UTF-8 or UTF-16LE hits
        name_hits = []
        for orig_name in matched_names:
            for enc in ("utf-8", "utf-16-le"):
                nb = orig_name.encode(enc, "ignore")
                if not nb:
                    continue
                start = 0
                while True:
                    idx = data.find(nb, start)
                    if idx < 0:
                        break
                    name_hits.append((orig_name, idx))
                    start = idx + len(nb)
        if not name_hits:
            return
        for u, upos in uuid_hits:
            best_name, best_dist = None, None
            for orig_name, npos in name_hits:
                d = abs(upos - npos)
                if d <= 8192 and (best_dist is None or d < best_dist):
                    best_name, best_dist = orig_name, d
            if best_name is None:
                continue
            prev = candidates.setdefault(u, {})
            if best_name not in prev or prev[best_name] > best_dist:
                prev[best_name] = best_dist

    for raw, bodies in index_streams:
        _scan_stream(raw)
        for d in bodies:
            _scan_stream(d)

    for u, name_dists in candidates.items():
        mapping[u] = min(name_dists.items(), key=lambda kv: kv[1])[0]
    return mapping


def export_timeline_drt(resolve_app, timeline, work_dir: str, idx: int = 1) -> Optional[str]:
    """Export one timeline to a short safe scratch .drt path."""
    try:
        name = timeline.GetName() or f"timeline_{idx}"
    except Exception:
        name = f"timeline_{idx}"
    drt_path = os.path.join(work_dir, f"tl_{idx:04d}.drt")
    export_type = getattr(resolve_app, "EXPORT_DRT", None)
    try:
        if export_type is not None:
            ok = timeline.Export(drt_path, export_type)
        else:
            ok = timeline.Export(drt_path, "drt")
    except Exception as e:
        print(f"Export DRT raised for '{name}': {e}")
        return None
    if not ok or not os.path.isfile(drt_path):
        print(f"Export DRT returned {ok!r} for '{name}', exists: {os.path.isfile(drt_path)}")
        return None
    return drt_path


def scan_drt(drt_path: str, timeline_name: str, zstd_module,
             errors_out: Optional[list] = None,
             failed_counter: Optional[list] = None) -> list:
    """Scan a .drt file (plain XML or ZIP) for LUT/DCTL/plugin refs."""
    refs = []
    source = f"DRT/{os.path.basename(drt_path)}"
    dctx = _make_decompressor(zstd_module)

    def _scan_stream_bytes(data: bytes):
        out = _scan_decompressed(data, source, is_protobuf=False)
        text = data.decode("utf-8", "replace")
        bodies, bad = _extract_bodies_from_text(text, dctx)
        if failed_counter is not None:
            failed_counter[0] += bad
        for d in bodies:
            out.extend(_scan_decompressed(d, source, is_protobuf=True))
        return out

    try:
        with open(drt_path, "rb") as f:
            head = f.read(4)
    except OSError as e:
        if errors_out is not None:
            errors_out.append(f"Could not read DRT for '{timeline_name}': {e}")
        return refs

    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(drt_path) as zf:
                for inner in zf.namelist():
                    try:
                        data = zf.read(inner)
                    except Exception:
                        continue
                    refs.extend(_scan_stream_bytes(data))
        except Exception as e:
            if errors_out is not None:
                errors_out.append(f"Corrupt DRT zip for '{timeline_name}': {e}")
            return refs
    else:
        try:
            with open(drt_path, "rb") as f:
                data = f.read()
            refs.extend(_scan_stream_bytes(data))
        except OSError as e:
            if errors_out is not None:
                errors_out.append(f"Failed reading DRT '{timeline_name}': {e}")
            return refs

    seen = set()
    unique = []
    for r in refs:
        key = (r.kind, r.norm_path)
        if key in seen:
            continue
        seen.add(key)
        r.timelines = [timeline_name]
        unique.append(r)
    return unique


def scan_drp(drp_path: str, all_timeline_names: list,
             uuid_to_name: dict, zstd_module,
             errors_out: Optional[list] = None,
             failed_counter: Optional[list] = None) -> list:
    """Walk every inner XML in the DRP (scanning both plain XML and zstd bodies)."""
    refs = []
    dctx = _make_decompressor(zstd_module)
    name_cfs = [(n, n.casefold()) for n in all_timeline_names if n]

    try:
        zf = zipfile.ZipFile(drp_path)
    except (zipfile.BadZipFile, OSError) as e:
        msg = f"DRP open failed ({drp_path}): {e}"
        print(msg)
        if errors_out is not None:
            errors_out.append(msg)
        return refs

    try:
        names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        seq_uuids = []
        for n in names:
            norm = n.replace("\\", "/").lower()
            if norm.startswith("seqcontainer/"):
                seq_uuids.append(norm.rsplit("/", 1)[-1][:-4])

        # Read and decompress every XML stream ONCE (eliminates double decompression)
        decoded_streams: list[tuple[str, bytes, list[bytes]]] = []
        index_streams: list[tuple[bytes, list[bytes]]] = []
        for inner_name in names:
            try:
                raw_bytes = zf.read(inner_name)
            except Exception:
                continue
            text = raw_bytes.decode("utf-8", "replace")
            bodies, bad = _extract_bodies_from_text(text, dctx)
            if failed_counter is not None:
                failed_counter[0] += bad
            decoded_streams.append((inner_name, raw_bytes, bodies))
            norm_low = inner_name.lower().replace("\\", "/")
            if not norm_low.startswith("seqcontainer/"):
                index_streams.append((raw_bytes, bodies))

        drp_uuid_map = build_drp_uuid_map(index_streams, seq_uuids, all_timeline_names)
        merged_uuid_map = dict(drp_uuid_map)
        merged_uuid_map.update({k.lower(): v for k, v in uuid_to_name.items()})

        for inner_name, raw_bytes, decompressed_bodies in decoded_streams:
            source = f"DRP/{inner_name}"
            matched_timelines = []
            low_inner = inner_name.lower().replace("\\", "/")

            if low_inner.startswith("seqcontainer/"):
                stem = os.path.splitext(os.path.basename(low_inner))[0]
                tl_name = merged_uuid_map.get(stem)
                if tl_name:
                    matched_timelines.append(tl_name)

            if not matched_timelines and name_cfs:
                cf_sets = [_casefolded_haystacks(raw_bytes)]
                cf_sets.extend(_casefolded_haystacks(b) for b in decompressed_bodies)
                for orig_name, ncf in name_cfs:
                    if len(ncf) < 2:
                        continue
                    for u8, u16e, u16o in cf_sets:
                        if ncf in u8 or ncf in u16e or ncf in u16o:
                            if orig_name not in matched_timelines:
                                matched_timelines.append(orig_name)
                            break

            # Scan BOTH outer plain XML and every decompressed protobuf Body
            file_refs = _scan_decompressed(raw_bytes, source, is_protobuf=False)
            for d in decompressed_bodies:
                file_refs.extend(_scan_decompressed(d, source, is_protobuf=True))
            for r in file_refs:
                r.timelines = list(matched_timelines)
            refs.extend(file_refs)
    finally:
        zf.close()
    return refs


# ---------------------------------------------------------------------------
# Copy path safety
# ---------------------------------------------------------------------------

def sanitize_copy_relpath(stored_path: str) -> str:
    """Turn a stored LUT/DCTL reference into a safe relative destination path."""
    sp = (stored_path or "").strip().strip('"').replace("\\", "/")
    if not sp:
        return "unnamed"
    if _is_abs_any(sp):
        return os.path.basename(sp.rstrip("/")) or "unnamed"
    parts = [p for p in sp.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return os.path.basename(sp.rstrip("/")) or "unnamed"
    return os.path.join(*parts) if parts else "unnamed"


# ---------------------------------------------------------------------------
# Timeline discovery & Resolve handles
# ---------------------------------------------------------------------------

def all_project_timelines(project) -> list:
    out = []
    try:
        count = project.GetTimelineCount() or 0
    except Exception:
        count = 0
    for i in range(1, count + 1):
        try:
            tl = project.GetTimelineByIndex(i)
        except Exception:
            tl = None
        if tl:
            try:
                out.append((tl.GetName(), tl))
            except Exception:
                pass
    return out


def selected_timelines(project) -> list:
    mp = project.GetMediaPool()
    if not mp:
        return []
    try:
        selected = mp.GetSelectedClips() or []
    except Exception:
        return []
    wanted_uids = set()
    wanted_names = set()
    for clip in selected:
        try:
            tl = clip.GetTimeline() if hasattr(clip, "GetTimeline") and callable(clip.GetTimeline) else None
            if tl is not None:
                uid = tl.GetUniqueId() if callable(getattr(tl, "GetUniqueId", None)) else ""
                if uid:
                    wanted_uids.add(uid)
                wanted_names.add(tl.GetName())
            elif clip.GetClipProperty("Type") == "Timeline":
                wanted_names.add(clip.GetName())
        except Exception:
            pass
    if not wanted_uids and not wanted_names:
        return []
    out = []
    for name, tl in all_project_timelines(project):
        uid = ""
        try:
            uid = tl.GetUniqueId() if callable(getattr(tl, "GetUniqueId", None)) else ""
        except Exception:
            uid = ""
        if (uid and uid in wanted_uids) or (not wanted_uids and name in wanted_names):
            out.append((name, tl))
    return out


def _get_resolve():
    res = globals().get("resolve")
    if res is not None:
        return res
    try:
        import DaVinciResolveScript as dvr  # type: ignore
        res = dvr.scriptapp("Resolve")
        if res is not None:
            return res
    except Exception:
        pass
    bmd_obj = globals().get("bmd")
    if bmd_obj is not None:
        try:
            return bmd_obj.scriptapp("Resolve")
        except Exception:
            pass
    import builtins
    if hasattr(builtins, "bmd"):
        try:
            return builtins.bmd.scriptapp("Resolve")
        except Exception:
            pass
    return None


def _try_import_zstandard():
    for mod_name in ("compression.zstd", "zstandard", "pyzstd"):
        try:
            return __import__(mod_name, fromlist=["*"])
        except ImportError:
            continue
    return None


def format_full_report(r: ScanResult, roots: Optional[list] = None) -> str:
    """Render the complete text report for a ScanResult."""
    if r is None:
        return ""
    roots = roots if roots is not None else r.roots
    lines = []
    lines.append(f"DCTL Report ({r.scan_mode} scan)")
    lines.append("=" * 60)
    if r.project_name:
        lines.append(f"Project:   {r.project_name}")
    if r.timestamp:
        lines.append(f"Timestamp: {r.timestamp}")
    lines.append(f"Source:    {r.drp_path}")
    lines.append(f"Timelines in scope ({len(r.timelines_scanned)}):")
    for n in r.timelines_scanned:
        lines.append(f"  - {n}")
    lines.append("")
    if r.errors or r.failed_bodies:
        lines.append("Warnings / Errors:")
        for err in r.errors:
            lines.append(f"  ! {err}")
        if r.failed_bodies:
            lines.append(f"  ! {r.failed_bodies} Body blob(s) failed zstd decompression.")
        lines.append("")
    lines.append("Search roots:")
    for root in roots:
        lines.append(f"  - {root}")
    lines.append("")
    lines.append("OFX plugin cache (installed plugins):")
    lines.append(f"  - {r.plugin_cache or '(not found - plugins not checked)'}")
    lines.append("")
    lines.append(f"Total unique references: {len(r.refs)}")
    lines.append(f"  Found:   {len(r.found)}")
    lines.append(f"  Missing: {len(r.missing)}")
    if r.unchecked:
        lines.append(f"  Not checked: {len(r.unchecked)}")
    lines.append("")

    builtin = [x for x in r.found if x.builtin]
    found = [x for x in r.found if not x.builtin]
    for status_name, items in (("MISSING", r.missing),
                               ("NOT CHECKED", r.unchecked),
                               ("FOUND", found)):
        for kind in ("DCTL", "LUT", PLUGIN_KIND):
            sub = [x for x in items if x.kind == kind]
            if not sub:
                continue
            lines.append(f"=== {status_name} {kind}s ({len(sub)}) ===")
            for ref in sub:
                if ref.is_file:
                    lines.append(f"  {ref.basename}")
                    lines.append(f"    stored:   {ref.path}")
                    if ref.resolved:
                        lines.append(f"    resolved: {ref.resolved}")
                    if ref.note:
                        lines.append(f"    note:     {ref.note}")
                else:
                    lines.append(f"  {ref.label or ref.path}")
                    lines.append(f"    id:       {ref.path}")
                    if ref.version:
                        state_lbl = "installed" if ref.resolved else "cached"
                        lines.append(f"    version:  {ref.version} ({state_lbl})")
                    if ref.resolved:
                        lines.append(f"    bundle:   {ref.resolved}")
                    if ref.note:
                        lines.append(f"    note:     {ref.note}")
                if ref.timelines:
                    lines.append(f"    timelines: {', '.join(ref.timelines)}")
                lines.append(f"    source:   {ref.source}")
            lines.append("")

    if builtin:
        lines.append(f"=== BUILT-IN Plugins ({len(builtin)}) ===")
        lines.append("  Ship with Resolve; not checked against the edition (Studio / free) in use.")
        for ref in builtin:
            line = f"  {ref.path}"
            if ref.timelines:
                line += f"   [{', '.join(ref.timelines)}]"
            lines.append(line)
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# UI (only defined when PySide6 is available)
# ---------------------------------------------------------------------------

if _PYSIDE6_ERROR is None:
    class MissingListDialog(QDialog):
        def __init__(self, missing_lines: str, count: int, parent=None,
                     title: str = "Missing Files",
                     header: Optional[str] = None):
            super().__init__(parent)
            self.setWindowTitle(f"{title} - {count} item(s)")
            self.setStyleSheet(DARK_STYLE)
            self.resize(800, 480)

            lay = QVBoxLayout(self)
            if header is None:
                header = (f"{count} missing file(s). Full expected paths, "
                          f"one per line (selectable):")
            lay.addWidget(QLabel(header))

            self.text = QPlainTextEdit()
            self.text.setPlainText(missing_lines)
            self.text.setReadOnly(True)
            lay.addWidget(self.text, 1)

            btn_row = QHBoxLayout()
            btn_row.addStretch()
            self.copy_btn = QPushButton("Copy All")
            self.copy_btn.clicked.connect(self._copy_all)
            close_btn = QPushButton("Close")
            close_btn.clicked.connect(self.accept)
            btn_row.addWidget(self.copy_btn)
            btn_row.addWidget(close_btn)
            lay.addLayout(btn_row)

        def _copy_all(self):
            QApplication.clipboard().setText(self.text.toPlainText())
            self.copy_btn.setText("Copied!")

    class ReportDialog(QDialog):
        def __init__(self, resolve_app, project, zstd_module, parent=None):
            super().__init__(parent)
            self.resolve_app = resolve_app
            self.project_manager = resolve_app.GetProjectManager()
            self.project = project
            self.zstd_module = zstd_module
            self.result: Optional[ScanResult] = None
            self._scanning = False

            self.setWindowTitle("DCTL Report v1.3")
            self.setStyleSheet(DARK_STYLE)
            self.resize(900, 740)

            self._build_ui()
            self._refresh_timelines()

        def _show_zstd_warning(self):
            if self.zstd_module is None:
                QMessageBox.warning(
                    self,
                    "zstandard not available",
                    "No zstd decompression package (`zstandard`, `pyzstd`, or "
                    "Python 3.14 `compression.zstd`) is installed in Resolve's "
                    "Python interpreter.\n\n"
                    f"Interpreter in use:\n  {sys.executable}\n\n"
                    f'Install with:\n  "{sys.executable}" -m pip install zstandard',
                )

        # --- UI construction ---------------------------------------------

        def _build_ui(self):
            root = QVBoxLayout(self)
            root.setSpacing(8)

            mode_box = QGroupBox("Scan scope")
            mode_lay = QHBoxLayout(mode_box)
            self.mode_current = QRadioButton("Current Timeline")
            self.mode_selected = QRadioButton("Checked / Selected Timelines")
            self.mode_all = QRadioButton("All Timelines")
            self.mode_group = QButtonGroup(self)
            for rb in (self.mode_current, self.mode_selected, self.mode_all):
                self.mode_group.addButton(rb)
            self.mode_group.buttonToggled.connect(self._on_mode_toggled)

            has_mp_sel = bool(selected_timelines(self.project))
            if has_mp_sel:
                self.mode_selected.setChecked(True)
            elif self.project.GetCurrentTimeline() is not None:
                self.mode_current.setChecked(True)
            else:
                self.mode_all.setChecked(True)

            mode_lay.addWidget(self.mode_current)
            mode_lay.addWidget(self.mode_selected)
            mode_lay.addWidget(self.mode_all)
            mode_lay.addStretch()
            self.tl_all_btn = QPushButton("Check All")
            self.tl_none_btn = QPushButton("Check None")
            self.tl_all_btn.clicked.connect(lambda: self._set_all_checks(True))
            self.tl_none_btn.clicked.connect(lambda: self._set_all_checks(False))
            self.refresh_btn = QPushButton("Refresh")
            self.refresh_btn.clicked.connect(self._refresh_timelines)
            mode_lay.addWidget(self.tl_all_btn)
            mode_lay.addWidget(self.tl_none_btn)
            mode_lay.addWidget(self.refresh_btn)
            root.addWidget(mode_box)

            tl_box = QGroupBox("Timelines in scope")
            tl_lay = QVBoxLayout(tl_box)
            self.tl_list = QListWidget()
            self.tl_list.setSelectionMode(QAbstractItemView.NoSelection)
            self.tl_list.setMaximumHeight(130)
            tl_lay.addWidget(self.tl_list)
            root.addWidget(tl_box)

            scan_row = QHBoxLayout()
            self.scan_btn = QPushButton("Scan Project")
            self.scan_btn.setObjectName("Primary")
            self.scan_btn.clicked.connect(self._do_scan)
            self.scan_file_btn = QPushButton("Scan File (.drp / .drt)...")
            self.scan_file_btn.clicked.connect(self._do_scan_file)
            self.rescan_luts_btn = QPushButton("Refresh LUT List && Re-scan")
            self.rescan_luts_btn.clicked.connect(self._do_refresh_luts_and_scan)
            scan_row.addWidget(self.scan_btn)
            scan_row.addWidget(self.scan_file_btn)
            scan_row.addWidget(self.rescan_luts_btn)
            self.progress = QProgressBar()
            self.progress.setMinimum(0)
            self.progress.setMaximum(100)
            self.progress.setValue(0)
            scan_row.addWidget(self.progress, 1)
            root.addLayout(scan_row)

            sep = QFrame()
            sep.setObjectName("Separator")
            sep.setFrameShape(QFrame.HLine)
            root.addWidget(sep)

            self.summary = QLabel("Not scanned yet.")
            self.summary.setWordWrap(True)
            root.addWidget(self.summary)

            # Inline filterable results table
            filter_row = QHBoxLayout()
            filter_row.addWidget(QLabel("Filter:"))
            self.status_filter = QComboBox()
            self.status_filter.addItems(["All", "Missing", "Found", "Built-in", "Not Checked"])
            self.status_filter.currentIndexChanged.connect(self._populate_table)
            self.search_box = QLineEdit()
            self.search_box.setPlaceholderText("Search name, path, plugin ID, timeline...")
            self.search_box.textChanged.connect(self._populate_table)
            filter_row.addWidget(self.status_filter)
            filter_row.addWidget(self.search_box, 1)
            root.addLayout(filter_row)

            self.table = QTableWidget(0, 5)
            self.table.setHorizontalHeaderLabels(["Status", "Kind", "Name", "Path / Details", "Timelines"])
            self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
            self.table.setAlternatingRowColors(True)
            self.table.verticalHeader().setVisible(False)
            self.table.setContextMenuPolicy(Qt.CustomContextMenu)
            self.table.customContextMenuRequested.connect(self._table_context_menu)
            hdr = self.table.horizontalHeader()
            hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.Interactive)
            hdr.setSectionResizeMode(3, QHeaderView.Stretch)
            hdr.setSectionResizeMode(4, QHeaderView.Interactive)
            self.table.setColumnWidth(2, 200)
            self.table.setColumnWidth(4, 150)
            root.addWidget(self.table, 1)

            act_box = QGroupBox("Actions")
            act_lay = QHBoxLayout(act_box)
            self.missing_btn = QPushButton("Show Missing List...")
            self.missing_btn.clicked.connect(self._do_missing)
            self.complete_btn = QPushButton("Show Complete List...")
            self.complete_btn.clicked.connect(self._do_complete)
            self.copy_btn = QPushButton("Copy Existing Files...")
            self.copy_btn.clicked.connect(self._do_copy)
            self.report_btn = QPushButton("Export Report...")
            self.report_btn.clicked.connect(self._do_report)
            self.close_btn = QPushButton("Close")
            self.close_btn.clicked.connect(self.accept)
            for b in (self.copy_btn, self.missing_btn, self.complete_btn, self.report_btn):
                b.setEnabled(False)
                act_lay.addWidget(b)
            act_lay.addStretch()
            act_lay.addWidget(self.close_btn)
            root.addWidget(act_box)

        # --- Timeline list -----------------------------------------------

        def _on_mode_toggled(self, _btn, checked: bool):
            if checked and not self._scanning:
                self._refresh_timelines()

        def _set_all_checks(self, checked: bool):
            state = Qt.Checked if checked else Qt.Unchecked
            for i in range(self.tl_list.count()):
                item = self.tl_list.item(i)
                if item.flags() & Qt.ItemIsUserCheckable:
                    item.setCheckState(state)
            self._update_scan_enabled()

        def _update_scan_enabled(self):
            has_zstd = self.zstd_module is not None
            self.scan_file_btn.setEnabled(has_zstd and not self._scanning)
            self.rescan_luts_btn.setEnabled(has_zstd and not self._scanning)
            if not has_zstd or self._scanning:
                self.scan_btn.setEnabled(False)
                return
            self.scan_btn.setEnabled(bool(self._checked_timelines()))

        def _checked_timelines(self) -> list:
            if self.mode_current.isChecked():
                tl = self.project.GetCurrentTimeline()
                return [(tl.GetName(), tl)] if tl else []
            if self.mode_all.isChecked():
                return all_project_timelines(self.project)
            out = []
            for i in range(self.tl_list.count()):
                item = self.tl_list.item(i)
                tl = item.data(Qt.UserRole)
                if tl is not None and item.checkState() == Qt.Checked:
                    out.append((item.text(), tl))
            return out

        def _refresh_timelines(self):
            if self._scanning:
                return
            self.tl_list.clear()
            is_sel = self.mode_selected.isChecked()
            self.tl_all_btn.setVisible(is_sel)
            self.tl_none_btn.setVisible(is_sel)

            if self.mode_current.isChecked():
                tl = self.project.GetCurrentTimeline()
                if tl:
                    item = QListWidgetItem(f"{tl.GetName()}  (active)")
                    item.setData(Qt.UserRole, tl)
                    self.tl_list.addItem(item)
                else:
                    item = QListWidgetItem("(no timeline is currently open)")
                    item.setForeground(Qt.gray)
                    self.tl_list.addItem(item)
            elif self.mode_all.isChecked():
                tls = all_project_timelines(self.project)
                if not tls:
                    item = QListWidgetItem("(no timelines in project)")
                    item.setForeground(Qt.gray)
                    self.tl_list.addItem(item)
                else:
                    for name, tl in tls:
                        item = QListWidgetItem(name)
                        item.setData(Qt.UserRole, tl)
                        self.tl_list.addItem(item)
            else:
                all_tls = all_project_timelines(self.project)
                if not all_tls:
                    item = QListWidgetItem("(no timelines in project)")
                    item.setForeground(Qt.gray)
                    self.tl_list.addItem(item)
                else:
                    mp_sel_names = {n for n, _ in selected_timelines(self.project)}
                    cur_tl = self.project.GetCurrentTimeline()
                    cur_name = cur_tl.GetName() if cur_tl else None
                    for name, tl in all_tls:
                        item = QListWidgetItem(name)
                        item.setData(Qt.UserRole, tl)
                        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                        checked = (name in mp_sel_names) if mp_sel_names else (name == cur_name)
                        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                        self.tl_list.addItem(item)
            try:
                self.tl_list.itemChanged.disconnect()
            except Exception:
                pass
            if is_sel:
                self.tl_list.itemChanged.connect(lambda _it: self._update_scan_enabled())
            self._update_scan_enabled()

        # --- Scanning ----------------------------------------------------

        def _set_busy(self, busy: bool):
            self._scanning = busy
            for w in (self.mode_current, self.mode_selected, self.mode_all,
                      self.refresh_btn, self.tl_all_btn, self.tl_none_btn,
                      self.tl_list, self.close_btn):
                w.setEnabled(not busy)
            if busy:
                for b in (self.scan_btn, self.scan_file_btn, self.rescan_luts_btn,
                          self.copy_btn, self.missing_btn, self.complete_btn, self.report_btn):
                    b.setEnabled(False)
            else:
                self._update_scan_enabled()
                has_res = self.result is not None
                self.copy_btn.setEnabled(has_res and bool(self.result.found_files))
                self.missing_btn.setEnabled(has_res and bool(self.result.missing))
                self.complete_btn.setEnabled(has_res and bool(self.result.refs))
                self.report_btn.setEnabled(has_res and bool(self.result.refs))

        def _finalize_scan(self, raw_refs: list, scope_names: list,
                           source_desc: str, scan_mode: str,
                           errors: list, failed_bodies: int):
            seen = {}
            for ref in raw_refs:
                key = (ref.kind, ref.norm_path)
                if key in seen:
                    existing = seen[key]
                    for t in ref.timelines:
                        if t not in existing.timelines:
                            existing.timelines.append(t)
                else:
                    seen[key] = ref

            result = ScanResult()
            result.refs = list(seen.values())
            result.timelines_scanned = scope_names
            result.drp_path = source_desc
            result.errors = errors
            result.failed_bodies = failed_bodies
            result.scan_mode = scan_mode
            result.timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                result.project_name = self.project.GetName() or ""
            except Exception:
                result.project_name = ""

            roots = get_roots()
            result.roots = roots
            lut_index = build_lut_index(roots)
            installed, result.plugin_cache, binary_paths = load_installed_plugins()
            live_effects, is_studio = load_live_effects_info(self.resolve_app)

            extra_includes = []
            for ref in result.refs:
                if ref.is_file:
                    notes = []
                    ref.resolved = resolve_reference(ref.path, roots, index=lut_index, note_out=notes)
                    if notes and not ref.note:
                        ref.note = "; ".join(notes)
                    if ref.resolved and ref.norm_path.endswith(".dctl"):
                        val_note = validate_dctl_file(self.resolve_app, ref.resolved)
                        if val_note:
                            ref.note = f"{ref.note}; {val_note}" if ref.note else val_note
                        for inc_str, inc_res, parent in find_dctl_includes(
                                ref.resolved, roots, index=lut_index):
                            inc_ref = Reference(
                                "DCTL", inc_str,
                                f"DCTL #include ({os.path.basename(parent)})",
                                list(ref.timelines),
                                resolved=inc_res,
                                note=f"included by {os.path.basename(parent)}",
                            )
                            extra_includes.append(inc_ref)
                else:
                    apply_plugin_status(
                        ref, installed, binary_paths=binary_paths,
                        live_effects=live_effects, is_studio=is_studio)

            for inc_ref in extra_includes:
                k = (inc_ref.kind, inc_ref.norm_path)
                if k not in seen:
                    seen[k] = inc_ref
                    result.refs.append(inc_ref)

            result.refs.sort(key=lambda r: (KIND_ORDER.get(r.kind, 9), r.path.lower()))
            self.result = result
            self._populate_table()

            missing = result.missing
            found = result.found
            dctl_m = sum(1 for r in missing if r.kind == "DCTL")
            lut_m = sum(1 for r in missing if r.kind == "LUT")
            plug_m = sum(1 for r in missing if r.kind == PLUGIN_KIND)
            plugins = [r for r in result.refs if r.kind == PLUGIN_KIND]
            builtin = sum(1 for r in plugins if r.builtin)
            text = (
                f"Scanned {len(scope_names)} timeline(s) ({scan_mode}). "
                f"{len(result.refs)} unique ref(s): {len(found)} found, "
                f"{len(missing)} missing ({dctl_m} DCTL, {lut_m} LUT, {plug_m} plugin). "
                f"Plugins: {len(plugins)} ({builtin} built-in ResolveFX)."
            )
            if result.unchecked:
                text += f" {len(result.unchecked)} plugin(s) unchecked (OFX cache missing)."
            if errors or failed_bodies:
                text += f" WARNING: {len(errors)} export/read error(s), {failed_bodies} failed Body blob(s)!"
            self.summary.setText(text)
            self.progress.setValue(100)

        def _do_refresh_luts_and_scan(self):
            try:
                if hasattr(self.project, "RefreshLUTList") and callable(self.project.RefreshLUTList):
                    self.project.RefreshLUTList()
            except Exception as exc:
                print(f"RefreshLUTList warning: {exc}")
            self._do_scan()

        def _do_scan_file(self):
            if self.zstd_module is None:
                self._show_zstd_warning()
                return
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Resolve Project or Timeline File",
                os.path.expanduser("~"),
                "Resolve Files (*.drp *.drt);;All files (*.*)",
            )
            if not path:
                return
            self._set_busy(True)
            self.result = None
            try:
                self.progress.setValue(25)
                self.summary.setText(f"Scanning {os.path.basename(path)}...")
                QApplication.processEvents()
                errors = []
                failed_counter = [0]
                if path.lower().endswith(".drt"):
                    tl_name = os.path.splitext(os.path.basename(path))[0]
                    raw_refs = scan_drt(path, tl_name, self.zstd_module,
                                        errors_out=errors, failed_counter=failed_counter)
                    scope_names = [tl_name] if not errors else []
                    mode = "Offline DRT"
                else:
                    raw_refs = scan_drp(path, [], {}, self.zstd_module,
                                        errors_out=errors, failed_counter=failed_counter)
                    scope_names = ["(offline DRP)"] if not errors else []
                    mode = "Offline DRP"
                self.progress.setValue(85)
                QApplication.processEvents()
                self._finalize_scan(raw_refs, scope_names, path, mode, errors, failed_counter[0])
            except Exception as exc:
                QMessageBox.critical(self, "Scan failed", str(exc))
                self.summary.setText(f"Scan failed: {exc}")
                self.progress.setValue(0)
            finally:
                self._set_busy(False)

        def _do_scan(self):
            if self.zstd_module is None:
                self._show_zstd_warning()
                return
            in_scope = self._checked_timelines()
            if not in_scope:
                return
            scope_names = [n for n, _ in in_scope]
            all_timelines = all_project_timelines(self.project)
            all_names = [n for n, _ in all_timelines]
            uuid_to_name = {}
            for _name, _tl in all_timelines:
                uid_getter = getattr(_tl, "GetUniqueId", None)
                if callable(uid_getter):
                    try:
                        _uid = str(uid_getter() or "").strip()
                        if _uid:
                            uuid_to_name[_uid.lower()] = _name
                    except Exception:
                        pass

            self._set_busy(True)
            self.result = None
            self.progress.setValue(5)
            QApplication.processEvents()

            work_dir = ""
            errors = []
            failed_counter = [0]
            try:
                raw_refs = []
                if self.mode_all.isChecked():
                    self.summary.setText("Saving project...")
                    QApplication.processEvents()
                    try:
                        if self.project_manager:
                            self.project_manager.SaveProject()
                    except Exception as e:
                        print(f"SaveProject warning: {e}")

                    self.summary.setText("Exporting project (.drp)...")
                    self.progress.setValue(20)
                    QApplication.processEvents()

                    drp_path = export_project_drp(self.project_manager, self.project)
                    if not drp_path:
                        QMessageBox.critical(
                            self, "Export failed",
                            "Could not export the current project to a .drp file.")
                        self.progress.setValue(0)
                        self.summary.setText("Export failed.")
                        return

                    work_dir = os.path.dirname(drp_path)
                    self.summary.setText("Scanning DRP...")
                    self.progress.setValue(55)
                    QApplication.processEvents()
                    raw_refs = scan_drp(
                        drp_path, all_names, uuid_to_name, self.zstd_module,
                        errors_out=errors, failed_counter=failed_counter)
                    scanned_names = all_names if not errors else []
                    source_desc = drp_path
                    scan_mode = "DRP"
                else:
                    work_dir = tempfile.mkdtemp(prefix="resolve_dctl_drt_")
                    total = len(in_scope)
                    scanned_names = []
                    for i, (name, tl) in enumerate(in_scope, start=1):
                        self.summary.setText(f"Exporting timeline {i}/{total}: {name}")
                        self.progress.setValue(10 + int(75 * ((i - 1) / max(total, 1))))
                        QApplication.processEvents()
                        drt_path = export_timeline_drt(self.resolve_app, tl, work_dir, idx=i)
                        if not drt_path:
                            errors.append(f"Failed to export timeline '{name}' to DRT.")
                            continue
                        scanned_names.append(name)
                        raw_refs.extend(scan_drt(
                            drt_path, name, self.zstd_module,
                            errors_out=errors, failed_counter=failed_counter))
                    source_desc = work_dir
                    scan_mode = "DRT"

                self.progress.setValue(85)
                QApplication.processEvents()
                self._finalize_scan(raw_refs, scanned_names, source_desc,
                                    scan_mode, errors, failed_counter[0])
            except Exception as exc:
                QMessageBox.critical(self, "Scan failed", str(exc))
                self.summary.setText(f"Scan failed: {exc}")
                self.progress.setValue(0)
            finally:
                discard_work_dir(work_dir)
                self._set_busy(False)

        # --- Inline Table ------------------------------------------------

        def _populate_table(self):
            self.table.setRowCount(0)
            if not self.result:
                return
            filt = self.status_filter.currentText()
            query = self.search_box.text().strip().lower()

            rows = []
            for ref in self.result.refs:
                if ref.missing:
                    status = "MISSING"
                elif ref.builtin:
                    status = "Built-in"
                elif ref.unknown:
                    status = "Not Checked"
                else:
                    status = "Found"

                if filt == "Missing" and status != "MISSING":
                    continue
                elif filt == "Found" and status != "Found":
                    continue
                elif filt == "Built-in" and status != "Built-in":
                    continue
                elif filt == "Not Checked" and status != "Not Checked":
                    continue

                detail = ref.resolved or ref.path
                if ref.note:
                    detail = f"{detail}  ({ref.note})"
                tls = ", ".join(ref.timelines)
                hay = f"{status} {ref.kind} {ref.display} {detail} {tls}".lower()
                if query and query not in hay:
                    continue
                rows.append((status, ref, detail, tls))

            self.table.setRowCount(len(rows))
            for r_idx, (status, ref, detail, tls) in enumerate(rows):
                s_item = QTableWidgetItem(status)
                if status == "MISSING":
                    s_item.setForeground(QColor("#ff7070"))
                elif status == "Found":
                    s_item.setForeground(QColor("#70d080"))
                elif status == "Built-in":
                    s_item.setForeground(QColor("#8ab4f8"))
                else:
                    s_item.setForeground(QColor("#e0b060"))

                k_item = QTableWidgetItem(ref.kind)
                n_item = QTableWidgetItem(ref.display)
                d_item = QTableWidgetItem(detail)
                d_item.setData(Qt.UserRole, ref.resolved or ref.path)
                t_item = QTableWidgetItem(tls)
                for col, it in enumerate((s_item, k_item, n_item, d_item, t_item)):
                    self.table.setItem(r_idx, col, it)

        def _table_context_menu(self, pos):
            item = self.table.itemAt(pos)
            if item is None:
                return
            row = item.row()
            d_item = self.table.item(row, 3)
            path_val = d_item.data(Qt.UserRole) if d_item else ""
            if not path_val:
                return
            menu = QMenu(self)
            copy_act = QAction("Copy Path / ID", self)
            copy_act.triggered.connect(lambda: QApplication.clipboard().setText(str(path_val)))
            menu.addAction(copy_act)
            if os.path.exists(str(path_val)):
                rev_act = QAction("Reveal in File Manager", self)
                rev_act.triggered.connect(lambda: self._reveal_path(str(path_val)))
                menu.addAction(rev_act)
            menu.exec(self.table.viewport().mapToGlobal(pos))

        def _reveal_path(self, p: str):
            try:
                if platform.system() == "Windows":
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
                elif platform.system() == "Darwin":
                    subprocess.Popen(["open", "-R", p])
                else:
                    subprocess.Popen(["xdg-open", os.path.dirname(p)])
            except Exception as exc:
                QMessageBox.warning(self, "Reveal failed", str(exc))

        # --- Actions -----------------------------------------------------

        def _do_copy(self):
            if not self.result:
                return
            found = self.result.found_files
            if not found:
                QMessageBox.information(self, "Nothing to copy", "No existing files to copy.")
                return
            dest = QFileDialog.getExistingDirectory(
                self, "Select destination folder for collected files")
            if not dest:
                return

            dest_real = os.path.realpath(dest)
            copied = 0
            skipped = 0
            errors = []
            for ref in found:
                if not ref.resolved or not os.path.isfile(ref.resolved):
                    errors.append(f"{ref.path}: source file no longer exists")
                    continue
                rel = sanitize_copy_relpath(ref.path)
                out_path = os.path.normpath(os.path.join(dest_real, rel))
                try:
                    if os.path.commonpath([dest_real, os.path.abspath(out_path)]) != dest_real:
                        out_path = os.path.join(dest_real, os.path.basename(rel))
                    os.makedirs(os.path.dirname(out_path), exist_ok=True)
                    if os.path.lexists(out_path):
                        # Check if different resolved source file collided on basename
                        try:
                            same = os.path.samefile(ref.resolved, out_path)
                        except OSError:
                            same = False
                        if same:
                            skipped += 1
                            continue
                        stem, ext = os.path.splitext(out_path)
                        idx = 2
                        while os.path.lexists(f"{stem}_{idx}{ext}"):
                            idx += 1
                        out_path = f"{stem}_{idx}{ext}"
                    shutil.copy2(ref.resolved, out_path)
                    copied += 1
                except Exception as e:
                    errors.append(f"{ref.path}: {e}")

            msg = f"Copied {copied} file(s) to:\n{dest}"
            if skipped:
                msg += f"\n\nSkipped {skipped} identical file(s) already present."
            if errors:
                msg += "\n\nErrors:\n" + "\n".join(errors[:10])
                if len(errors) > 10:
                    msg += f"\n... and {len(errors) - 10} more."
            QMessageBox.information(self, "Copy complete", msg)

        def _do_missing(self):
            if not self.result:
                return
            missing = self.result.missing
            if not missing:
                QMessageBox.information(self, "Nothing missing", "No missing files were found.")
                return
            roots = self.result.roots or get_roots()
            primary_root = roots[0] if roots else ""
            lines = []
            for ref in missing:
                if not ref.is_file:
                    continue
                sp = ref.path.strip().strip('"').replace("\\", "/")
                if _is_abs_any(sp):
                    full = os.path.normpath(sp)
                else:
                    full = os.path.normpath(os.path.join(primary_root, sp)) if primary_root else sp
                if ref.note:
                    full += f"  ({ref.note})"
                lines.append(full)
            n_files = len(lines)
            plugins = [r for r in missing if not r.is_file]
            if plugins:
                if lines:
                    lines.append("")
                lines.append("Missing OFX plugins:")
                for ref in plugins:
                    line = ref.display
                    if ref.note:
                        line += f"  ({ref.note})"
                    lines.append(line)
            dlg = MissingListDialog(
                "\n".join(lines), len(missing), self,
                title="Missing Files and Plugins",
                header=f"{n_files} missing file(s) and {len(plugins)} missing plugin(s):",
            )
            dlg.exec()

        def _do_complete(self):
            if not self.result:
                return
            refs = list(self.result.refs)
            if not refs:
                QMessageBox.information(self, "Nothing to show",
                                        "No LUT, DCTL or plugin references were found.")
                return
            roots = self.result.roots or get_roots()
            primary_root = roots[0] if roots else ""
            refs.sort(key=lambda r: (KIND_ORDER.get(r.kind, 9),
                                     not r.missing,
                                     r.builtin,
                                     r.display.lower()))
            lines = []
            plugin_header_done = False
            for ref in refs:
                if not ref.is_file:
                    if not plugin_header_done:
                        plugin_header_done = True
                        if lines:
                            lines.append("")
                        lines.append("OFX plugins:")
                    if ref.builtin:
                        lines.append(f"{ref.display} ({BUILTIN_PLUGIN_NOTE})")
                    elif ref.unknown:
                        lines.append(f"{ref.display} (not checked)")
                    elif ref.resolved:
                        lines.append(f"{ref.display}  ->  {os.path.normpath(ref.resolved)}")
                    else:
                        note_s = f" - {ref.note}" if ref.note else ""
                        lines.append(f"{ref.display} (missing{note_s})")
                    continue
                if ref.resolved:
                    note_s = f"  [{ref.note}]" if ref.note else ""
                    lines.append(f"{os.path.normpath(ref.resolved)}{note_s}")
                else:
                    sp = ref.path.strip().strip('"').replace("\\", "/")
                    if _is_abs_any(sp):
                        path = os.path.normpath(sp)
                    else:
                        path = os.path.normpath(os.path.join(primary_root, sp)) if primary_root else os.path.normpath(sp)
                    note_s = f" - {ref.note}" if ref.note else ""
                    lines.append(f"{path} (missing{note_s})")
            dlg = MissingListDialog(
                "\n".join(lines), len(refs), self,
                title="Complete List",
                header=f"{len(refs)} reference(s):",
            )
            dlg.exec()

        def _do_report(self):
            if not self.result:
                return
            proj_slug = re.sub(r"[^\w\-]+", "_", self.result.project_name or "project").strip("_") or "project"
            default_path = os.path.join(os.path.expanduser("~"), f"{proj_slug}_dctl_report.txt")
            path, selected_filter = QFileDialog.getSaveFileName(
                self, "Save full report", default_path,
                "Text file (*.txt);;JSON file (*.json);;CSV file (*.csv);;All files (*.*)")
            if not path:
                return
            try:
                low = path.lower()
                if low.endswith(".json") or "JSON" in selected_filter:
                    payload = {
                        "project": self.result.project_name,
                        "timestamp": self.result.timestamp,
                        "scan_mode": self.result.scan_mode,
                        "timelines": self.result.timelines_scanned,
                        "roots": self.result.roots,
                        "plugin_cache": self.result.plugin_cache,
                        "errors": self.result.errors,
                        "failed_bodies": self.result.failed_bodies,
                        "references": [
                            {
                                "kind": ref.kind,
                                "status": ("missing" if ref.missing else "builtin" if ref.builtin else "unknown" if ref.unknown else "found"),
                                "path": ref.path,
                                "resolved": ref.resolved,
                                "label": ref.label,
                                "version": ref.version,
                                "timelines": ref.timelines,
                                "source": ref.source,
                                "note": ref.note,
                            }
                            for ref in self.result.refs
                        ],
                    }
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(payload, f, indent=2)
                elif low.endswith(".csv") or "CSV" in selected_filter:
                    with open(path, "w", encoding="utf-8", newline="") as f:
                        writer = csv.writer(f)
                        writer.writerow(["Status", "Kind", "Name", "Stored Path / ID",
                                         "Resolved Path", "Version", "Timelines", "Source", "Note"])
                        for ref in self.result.refs:
                            st = ("missing" if ref.missing else "builtin" if ref.builtin else "unknown" if ref.unknown else "found")
                            writer.writerow([
                                st, ref.kind, ref.display, ref.path,
                                ref.resolved or "", ref.version,
                                "; ".join(ref.timelines), ref.source, ref.note,
                            ])
                else:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(format_full_report(self.result))
                QMessageBox.information(self, "Report saved", f"Wrote report to:\n{path}")
            except Exception as e:
                QMessageBox.critical(self, "Save failed", str(e))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    if _PYSIDE6_ERROR is not None:
        print(f"Error: PySide6 is required (DaVinci Resolve 19+): {_PYSIDE6_ERROR}")
        return

    resolve_app = _get_resolve()
    app = QApplication.instance()
    standalone = app is None
    if standalone:
        app = QApplication(sys.argv)

    if resolve_app is None:
        QMessageBox.critical(None, "DCTL Report", "Could not connect to DaVinci Resolve scripting API.")
        return

    pm = resolve_app.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    if not project:
        QMessageBox.warning(None, "DCTL Report", "No project is currently open in DaVinci Resolve.")
        return

    zstd_module = _try_import_zstandard()
    print("=== DCTL Report v1.3 loaded ===")

    dlg = ReportDialog(resolve_app, project, zstd_module)
    dlg.setWindowModality(Qt.NonModal)
    dlg.setModal(False)
    dlg.show()
    dlg._show_zstd_warning()

    if standalone:
        app.exec()
    else:
        loop = QEventLoop()
        dlg.finished.connect(loop.quit)
        loop.exec()

    print("=== DCTL Report closed ===")


main()
