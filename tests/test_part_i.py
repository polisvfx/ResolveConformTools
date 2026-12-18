"""
Part I test: DCTL Report plugin reporting.

Covers the three dataclass-free functions behind the plugin section of the
report: finding OFX plugin identifiers in a decompressed project body,
parsing Resolve's OFX plugin cache, and deciding found / missing / built-in.

The script calls main() at import (and needs PySide6), so the real functions
are extracted from source via ast and exec'd into one namespace — the test
exercises the shipped source rather than a copy.

The body fixtures reproduce the framing seen in a real export from Resolve
21.2 (2026-11-16): a length-prefixed identifier, a newline, about ten framing
bytes, then "OfxImageEffectContext...".

No Resolve needed.
"""

import __future__
import ast
import html
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Optional


def _repo_root():
    """Repo root = the parent of this tests/ directory (see test_part_e)."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        cwd = os.path.abspath(os.getcwd())
        if os.path.basename(cwd) == "tests":
            here = cwd
        else:
            here = os.path.join(cwd, "tests")
    return os.path.dirname(here)


REPO = _repo_root()
SCRIPT = os.path.join(REPO, "DCTL Report.py")
WANTED_CLASSES = ["Reference", "ScanResult"]
WANTED_CONST_CALLS = {"DCTL_RE", "LUT_RE", "DCTL_INCLUDE_RE"}
WANTED = [
    "load_live_effects_info", "validate_dctl_file",
    "_is_abs_any", "_has_filename_stem", "_strip_protobuf_prefix",
    "_scan_decompressed", "scan_plugin_ids", "_cache_version_key",
    "_parse_bundle_et", "parse_ofx_plugin_cache", "parse_ofx_binary_paths",
    "classify_plugin", "build_lut_index", "resolve_reference",
    "find_dctl_includes", "sanitize_copy_relpath", "_make_decompressor",
    "_decompress_zstd", "_decompress_body", "_extract_bodies_from_text",
    "_casefolded_haystacks", "build_drp_uuid_map", "scan_drp", "scan_drt",
    "format_full_report",
]

_SELF_CONTAINED_NODES = (
    ast.Constant, ast.BinOp, ast.UnaryOp, ast.Tuple, ast.List, ast.Set, ast.Dict,
    ast.operator, ast.unaryop, ast.expr_context,
)


def _is_self_contained(node):
    return all(isinstance(sub, _SELF_CONTAINED_NODES) for sub in ast.walk(node))


def extract(path, names):
    """Pull named top-level classes, functions, self-contained constants & regexes."""
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src)
    consts = [n for n in tree.body
              if isinstance(n, ast.Assign) and len(n.targets) == 1
              and isinstance(n.targets[0], ast.Name)
              and (n.targets[0].id in WANTED_CONST_CALLS
                   or (n.targets[0].id.isupper() and _is_self_contained(n.value)))]
    classes = [n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name in WANTED_CLASSES]
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    missing = set(names) - {n.name for n in nodes}
    if missing:
        raise SystemExit(f"not found in source: {sorted(missing)}")
    ns = {
        "print": print, "os": os, "re": re, "html": html, "ET": ET,
        "zipfile": zipfile, "dataclass": dataclass, "field": field,
        "Optional": Optional, "shutil": shutil, "tempfile": tempfile,
    }
    module = ast.Module(body=consts + classes + nodes, type_ignores=[])
    exec(compile(module, path, "exec",
                 flags=__future__.annotations.compiler_flag), ns)
    for n in nodes:
        print(f"  extracted {n.name}()  lines {n.lineno}-{n.end_lineno}")
    return ns


ns = extract(SCRIPT, WANTED)
scan_plugin_ids = ns["scan_plugin_ids"]
parse_ofx_plugin_cache = ns["parse_ofx_plugin_cache"]
classify_plugin = ns["classify_plugin"]

fails = []


def check(label, got, want):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"         got:  {got!r}")
        print(f"         want: {want!r}")
        fails.append(label)


# ---------------------------------------------------------------------------
# scan_plugin_ids
# ---------------------------------------------------------------------------

print("\nscan_plugin_ids")

UUID = b"901256a9-3e42-4067-9c96-55808625fcc8"


def effect(ident, context=b"Filter", n=1):
    """One effect record, framed as Resolve 21.2 writes it."""
    ident = ident.encode("ascii")
    ctx = b"OfxImageEffectContext" + context + b"_" + UUID + b"_%d" % n
    return (b"\n" + bytes([len(ident) + 9]) + b"\x08\xc9\x80\x80\x80\x0c\x12"
            + bytes([len(ident) + 2]) + b"*" + bytes([len(ident)]) + ident
            + b"\n" + bytes([len(ctx) + 10]) + b"\x08\xde\x80\x80\x80\x0c\x12"
            + bytes([len(ctx) + 2]) + b"*" + bytes([len(ctx)]) + ctx
            + b"\n\n\x08\xe3\x80\x80\x80\x0c\x12\x02 \x01")


NOISE = b"\x00\x00\x80?\x12\x05\x03\x04\x05\x06\x12R\xc6\x04\n\n\x08\x81"

check("a third-party id is read as stored",
      scan_plugin_ids(NOISE + effect("net.sf.openfx.kromatikaplugin") + NOISE),
      ["net.sf.openfx.kromatikaplugin"])

check("a General-context effect is found too",
      scan_plugin_ids(effect("co.videovillage.filmbox3ofx", b"General")),
      ["co.videovillage.filmbox3ofx"])

# Lengths 48-57 are the bytes "0"-"9": the length prefix looks like part of
# the id. 52 characters -> prefixed with "4"; 50 -> "2".
ID52 = "com.blackmagicdesign.resolvefx.colorspacetransformv2"
ID50 = "com.blackmagicdesign.resolvefx.chromaticadaptation"
check("fixture really has a 52-character id", len(ID52), 52)
check("a length byte that is a digit is not taken into the id",
      scan_plugin_ids(effect(ID52)), [ID52])
check("...nor for a 50-character id", scan_plugin_ids(effect(ID50)), [ID50])

# 65-90 / 97-122 are letters: every such length must still come out clean.
for length in (45, 46, 65, 77, 90, 95, 97, 110, 122):
    ident = "com.vendor." + "x" * (length - 11)
    check(f"id of {length} characters (length byte {bytes([length])!r})",
          scan_plugin_ids(effect(ident)), [ident])

check("several effects: first-seen order, duplicates dropped",
      scan_plugin_ids(effect("com.genarts.sapphire.Adjust.S_Gamma", n=1)
                      + NOISE + effect(ID52, n=2)
                      + effect("com.genarts.sapphire.Adjust.S_Gamma", n=3)
                      + effect("COM.GENARTS.SAPPHIRE.ADJUST.S_GAMMA", n=4)),
      ["com.genarts.sapphire.Adjust.S_Gamma", ID52])

check("a body with no effects yields nothing",
      scan_plugin_ids(NOISE * 20 + b"LUTs/Film Looks/Rec709 Kodak.cube"), [])

check("a context string with no id in front of it is ignored",
      scan_plugin_ids(b"\x00\x01\x02OfxImageEffectContextFilter_x_1"), [])

check("...also when text without a dot sits in front",
      scan_plugin_ids(b"\x00\x00somelabel\n\x08\x08OfxImageEffectContextFilter"),
      [])

check("an id whose length byte does not line up is kept if it has a dot",
      scan_plugin_ids(b"\x00\x00com.vendor.thing\n\x08OfxImageEffectContextFilter"),
      ["com.vendor.thing"])

check("empty input", scan_plugin_ids(b""), [])


# ---------------------------------------------------------------------------
# parse_ofx_plugin_cache
# ---------------------------------------------------------------------------

print("\nparse_ofx_plugin_cache")

CACHE = r'''<cache version="ResolveHostV1">
<bundle>
  <binary bundle_path="C:\OFX\Sapphire.ofx.bundle" path="C:\OFX\Sapphire.ofx.bundle\Contents\win64\Sapphire.ofx" mtime="1763400548" size="62818304" status="1" />
  <plugin name="com.genarts.sapphire.Adjust.S_Gamma" index="0" api="OfxImageEffectPluginAPI" api_version="1" major_version="1" minor_version="19000" >
    <apiproperties>
      <property name="OfxImageEffectPluginPropGrouping" >
        <value value=" Sapphire Adjust" />
      </property>
      <property name="OfxPropLabel" >
        <value value="S_Gamma" />
      </property>
      <property name="OfxPropRawLabel" >
        <value value="" />
      </property>
    </apiproperties>
  </plugin>
  <plugin name="com.genarts.sapphire.Adjust.S_Tint" index="1" api="OfxImageEffectPluginAPI" api_version="1" major_version="1" minor_version="19000" >
    <apiproperties>
      <property name="OfxPropLabel" >
        <value value="S_Tint &amp; Co" />
      </property>
    </apiproperties>
  </plugin>
</bundle>
<bundle>
  <binary bundle_path="C:\OFX\Old\NeatVideo5.ofx.bundle" path="x" mtime="1" size="1" status="1" />
  <plugin name="com.absoft.NeatVideo5" index="0" api="OfxImageEffectPluginAPI" api_version="1" major_version="5" minor_version="2" >
    <apiproperties>
      <property name="OfxPropLabel" >
        <value value="" />
      </property>
    </apiproperties>
  </plugin>
</bundle>
<bundle>
  <binary bundle_path="C:\OFX\NeatVideo5.ofx.bundle" path="x" mtime="1" size="1" status="0" />
  <plugin name="com.absoft.NeatVideo5" index="0" api="OfxImageEffectPluginAPI" api_version="1" major_version="5" minor_version="10" >
  </plugin>
</bundle>
<bundle>
  <binary bundle_path="C:\OFX\OpenDRT.ofx.bundle" path="x" mtime="0" size="0" status="2" />
</bundle>
</cache>
'''

cache = parse_ofx_plugin_cache(CACHE)
check("ids are keyed lower-cased",
      sorted(cache),
      ["com.absoft.neatvideo5", "com.genarts.sapphire.adjust.s_gamma",
       "com.genarts.sapphire.adjust.s_tint"])
check("an entry carries name, label, group, version and bundle",
      cache["com.genarts.sapphire.adjust.s_gamma"],
      [{"name": "com.genarts.sapphire.Adjust.S_Gamma", "label": "S_Gamma",
        "group": "Sapphire Adjust", "version": "1.19000",
        "bundle": "C:\\OFX\\Sapphire.ofx.bundle"}])
check("a property of one plugin does not leak into the next",
      cache["com.genarts.sapphire.adjust.s_tint"][0]["group"], "")
check("XML entities are unescaped",
      cache["com.genarts.sapphire.adjust.s_tint"][0]["label"], "S_Tint & Co")
check("the same id in two bundles gives two entries",
      [e["bundle"] for e in cache["com.absoft.neatvideo5"]],
      ["C:\\OFX\\Old\\NeatVideo5.ofx.bundle", "C:\\OFX\\NeatVideo5.ofx.bundle"])
check("a bundle with no plugins adds nothing", len(cache), 3)
check("an empty or foreign file parses to nothing",
      [parse_ofx_plugin_cache(""), parse_ofx_plugin_cache("<html></html>")],
      [{}, {}])


# ---------------------------------------------------------------------------
# classify_plugin
# ---------------------------------------------------------------------------

print("\nclassify_plugin")

everything = lambda p: True
nothing = lambda p: False
only_current = lambda p: "Old" not in p

got = classify_plugin("com.genarts.sapphire.adjust.s_gamma", cache, everything)
check("project ids are lower-cased; they still match the installed plugin",
      (got["status"], got["bundle"], got["version"]),
      ("found", "C:\\OFX\\Sapphire.ofx.bundle", "1.19000"))
check("an installed plugin gets its group and label", got["label"],
      "Sapphire Adjust / S_Gamma")

got = classify_plugin("net.sf.openfx.kromatikaplugin", cache, everything)
check("a plugin the cache does not list is missing, with no label",
      (got["status"], got["label"], got["bundle"]), ("missing", "", ""))

got = classify_plugin("com.blackmagicdesign.resolvefx.dctl", cache, nothing)
check("ResolveFX is built in, whatever the cache says", got["status"], "builtin")
check("...also with no cache at all",
      classify_plugin("com.blackmagicdesign.resolvefx.dctl", None)["status"],
      "builtin")

check("no cache: a third-party plugin is unknown, not missing",
      classify_plugin("com.absoft.neatvideo5", None, everything)["status"],
      "unknown")

got = classify_plugin("com.absoft.neatvideo5", cache, nothing)
check("listed in the cache but the bundle is gone: missing",
      got["status"], "missing")
check("...and the note says where it used to be",
      "C:\\OFX\\NeatVideo5.ofx.bundle" in got["note"], True)
check("...while the label is still known from the cache",
      got["label"], "com.absoft.NeatVideo5")

got = classify_plugin("com.absoft.neatvideo5", cache, only_current)
check("of two installs, only the one on disk counts",
      (got["status"], got["bundle"]),
      ("found", "C:\\OFX\\NeatVideo5.ofx.bundle"))

got = classify_plugin("com.absoft.neatvideo5", cache, everything)
check("with both on disk the newer version wins (5.10 over 5.2)",
      (got["bundle"], got["version"]),
      ("C:\\OFX\\NeatVideo5.ofx.bundle", "5.10"))

check("an empty cache makes everything third-party missing",
      classify_plugin("com.absoft.neatvideo5", {}, everything)["status"],
      "missing")


# ---------------------------------------------------------------------------
# v1.3 additions: extraction, binary check, LUT index, copy safety, includes
# ---------------------------------------------------------------------------

print("\nv1.3 scan_plugin_ids + binary check + cache sort")

# 1. Colon-delimited OpenFX plugin IDs
check("colon-delimited OpenFX id is preserved",
      scan_plugin_ids(effect("org.openeffects:BasicsExamplePlugin")),
      ["org.openeffects:BasicsExamplePlugin"])

# 2. 128-char ID with 2-byte varint length (0x80 0x01)
id128 = "com.vendor." + "a" * (128 - 11)
check("128-char id with 2-byte varint not truncated",
      scan_plugin_ids(b"*\x80\x01" + id128.encode("ascii") + b"\n\x08OfxImageEffectContextFilter"),
      [id128])

# 3. Unframed 60-char ID (not falsely sliced at internal 'a')
id60 = "com.vendor." + "a" * (60 - 11)
check("unframed 60-char id not truncated",
      scan_plugin_ids(b"\x00\x00" + id60.encode("ascii") + b"\n\x08OfxImageEffectContextFilter"),
      [id60])

# 4. Binary path check catches leftover empty .ofx.bundle dirs
bin_paths = ns["parse_ofx_binary_paths"](CACHE)
check("binary_paths captures Sapphire win64 .ofx",
      bin_paths.get("C:\\OFX\\Sapphire.ofx.bundle"),
      "C:\\OFX\\Sapphire.ofx.bundle\\Contents\\win64\\Sapphire.ofx")
only_bundle_dir = lambda p: p == "C:\\OFX\\Sapphire.ofx.bundle"
got_missing_bin = classify_plugin(
    "com.genarts.sapphire.adjust.s_gamma", cache, only_bundle_dir, binary_paths=bin_paths)
check("missing .ofx binary inside existing .ofx.bundle reports missing",
      got_missing_bin["status"], "missing")

# 5. Cache version sort prefers V10 > V2 > backup
sorted_caches = sorted([
    "OFXPluginCacheV2_backup.xml",
    "OFXPluginCacheV2.xml",
    "OFXPluginCacheV10.xml",
], key=ns["_cache_version_key"], reverse=True)
check("numeric cache sort prefers V10 > V2 > backup",
      sorted_caches,
      ["OFXPluginCacheV10.xml", "OFXPluginCacheV2.xml", "OFXPluginCacheV2_backup.xml"])

print("\nv1.3 _scan_decompressed (.dctle, Sony +, UTF-8, protobuf prefix, XML)")

_scan_decompressed = ns["_scan_decompressed"]
# .dctle is NOT truncated to .dctl
dctle_refs = _scan_decompressed(b"\x00Studio/Look.dctle\x00", "DRP/test")
check(".dctle extracted intact (not .dctl)",
      [(r.kind, r.path) for r in dctle_refs],
      [("DCTL", "Studio/Look.dctle")])

# Stock Sony LUT with '+'
sony_refs = _scan_decompressed(b"\x00Sony/SLog3SGamut3.CineToCine+709.cube\x00", "DRP/test")
check("Sony +709 LUT extracted intact",
      [(r.kind, r.path) for r in sony_refs],
      [("LUT", "Sony/SLog3SGamut3.CineToCine+709.cube")])

# Extended LUT formats + boundary rejection
ext_refs = _scan_decompressed(
    b"\x00A.vlt\x00B.clf\x00C.ctf\x00D.csp\x00E.3dlut\x00F.cube.bak\x00a.3dl\x00", "DRP/test")
check("extended LUT formats + 5-char a.3dl kept; .3dlut / .cube.bak ignored",
      [r.path for r in ext_refs],
      ["A.vlt", "B.clf", "C.ctf", "D.csp", "a.3dl"])

# UTF-8 path preserved
utf8_bytes = "Über_Look/Äöüß_Look.dctl".encode("utf-8")
utf8_refs = _scan_decompressed(b"\x00" + utf8_bytes + b"\x00", "DRP/test")
check("UTF-8 DCTL path preserved", [r.path for r in utf8_refs], ["Über_Look/Äöüß_Look.dctl"])

# Protobuf length byte 0x2f ('/') of a 47-byte path is stripped (does not turn relative into /Folder)
pb_path = b"Folder/My_47_Char_Path_With_Padding_123456.cube"
check("fixture path length is 47 (0x2f '/')", len(pb_path), 47)
pb_refs = _scan_decompressed(b"\x12" + bytes([len(pb_path)]) + pb_path + b"\x00", "DRP/test", is_protobuf=True)
check("protobuf length byte 0x2f stripped from relative path",
      [r.path for r in pb_refs], [pb_path.decode("ascii")])

# Plain XML entity unescaping
xml_refs = _scan_decompressed(b"<LUT>B&amp;W Look.cube</LUT>", "DRP/project.xml", is_protobuf=False)
check("plain XML unescapes &amp;", [r.path for r in xml_refs], ["B&W Look.cube"])

print("\nv1.3 resolve_reference, find_dctl_includes, sanitize_copy_relpath, report & DRP")

tmp = tempfile.mkdtemp(prefix="rct_part_i_")
try:
    r1 = os.path.join(tmp, "root1")
    r2 = os.path.join(tmp, "root2")
    os.makedirs(os.path.join(r1, "OldClient"))
    os.makedirs(os.path.join(r2, "NewShow", "sub"))
    old_lut = os.path.join(r1, "OldClient", "ShowLUT.cube")
    new_lut = os.path.join(r2, "NewShow", "ShowLUT.cube")
    with open(old_lut, "w", encoding="utf-8") as f:
        f.write("# old")
    with open(new_lut, "w", encoding="utf-8") as f:
        f.write("# new")

    # Exact relative path in roots[1] must beat basename match in roots[0]
    idx = ns["build_lut_index"]([r1, r2])
    resolved_new = ns["resolve_reference"]("NewShow/ShowLUT.cube", [r1, r2], index=idx)
    check("exact relative path in roots[1] beats basename in roots[0]",
          os.path.normcase(resolved_new), os.path.normcase(new_lut))

    # Case-insensitive lookup + subfolder mismatch note
    note_list = []
    resolved_sub = ns["resolve_reference"]("MissingDir/showlut.CUBE", [r1, r2], index=idx, note_out=note_list)
    check("case-insensitive basename fallback resolves",
          os.path.normcase(resolved_sub), os.path.normcase(old_lut))
    check("subfolder mismatch recorded in note", len(note_list) == 1, True)

    # DCTL #include discovery
    main_dctl = os.path.join(r2, "NewShow", "Look.dctl")
    inc_hdr = os.path.join(r2, "NewShow", "sub", "helper.h")
    with open(main_dctl, "w", encoding="utf-8") as f:
        f.write('#include "sub/helper.h"\n#include "missing_header.h"\n')
    with open(inc_hdr, "w", encoding="utf-8") as f:
        f.write("// header\n")
    idx2 = ns["build_lut_index"]([r1, r2])
    incs = ns["find_dctl_includes"](main_dctl, [r1, r2], index=idx2)
    check("find_dctl_includes finds 2 includes (1 found, 1 missing)",
          [(p, res is not None) for p, res, _ in incs],
          [("sub/helper.h", True), ("missing_header.h", False)])

    # Path traversal safety
    san = ns["sanitize_copy_relpath"]
    check("sanitize blocks .. traversal", san("../../evil.cube"), "evil.cube")
    check("sanitize blocks drive-relative C:foo/bar.cube", san("C:foo/bar.cube"), "bar.cube")
    check("sanitize keeps safe relative path",
          san("Sony/Look.cube").replace("\\", "/"), "Sony/Look.cube")

    # DRP outer XML scan + UTF-16LE timeline matching (incl. CJK) + error capture
    drp_path = os.path.join(tmp, "proj.drp")
    with zipfile.ZipFile(drp_path, "w") as zf:
        xml_body = (
            b'<?xml version="1.0" encoding="utf-8"?><Project>'
            b'<Name>Main \xc3\x9cbersicht</Name>'
            b'<MonitorLUT>Outer/Monitor_Look.cube</MonitorLUT>'
            b'<UTF16>' + "中Timeline".encode("utf-16-le") + b'</UTF16>'
            b'</Project>'
        )
        zf.writestr("project.xml", xml_body)
    errs = []
    drp_refs = ns["scan_drp"](drp_path, ["Main Übersicht", "中Timeline"], {}, None, errors_out=errs)
    check("scan_drp extracts LUT from outer plain XML",
          [(r.kind, r.path) for r in drp_refs],
          [("LUT", "Outer/Monitor_Look.cube")])
    check("scan_drp matches non-ASCII UTF-8 and CJK UTF-16LE timelines",
          sorted(drp_refs[0].timelines),
          ["Main Übersicht", "中Timeline"])

    # Report does NOT say (installed) for missing cached plugin
    sr = ns["ScanResult"](
        refs=[ns["Reference"](
            "Plugin", "com.absoft.neatvideo5", "DRP/x", ["TL1"],
            resolved=None, label="com.absoft.NeatVideo5", version="5.10",
            note="registered with Resolve, but its bundle is no longer at ...",
        )],
        timelines_scanned=["TL1"],
        scan_mode="DRP",
        roots=[r1],
    )
    rep_txt = ns["format_full_report"](sr)
    check("missing cached plugin does not say (installed)",
          "(installed)" not in rep_txt and "(cached)" in rep_txt, True)
finally:
    shutil.rmtree(tmp, ignore_errors=True)


# Phase 1: exact uuid_to_name overrides heuristic drp_uuid_map
print("\nPhase 1: scan_drp uuid_to_name precedence")
import zipfile
_tmp_drp = tempfile.mkdtemp(prefix="rct_drp_uuid_")
try:
    _drp_file = os.path.join(_tmp_drp, "test.drp")
    with zipfile.ZipFile(_drp_file, "w") as _zf:
        _zf.writestr("SeqContainer/11111111-2222-3333-4444-555555555555.xml",
                     "<xml>foo.cube</xml>")
    _r_uuid = ns["scan_drp"](
        _drp_file, ["ExactTimeline"],
        {"11111111-2222-3333-4444-555555555555": "ExactTimeline"},
        None)
    check("scan_drp attributes SeqContainer ref via uuid_to_name",
          any("ExactTimeline" in r.timelines for r in _r_uuid), True)
finally:
    shutil.rmtree(_tmp_drp, ignore_errors=True)

# Phase 2: ValidateDCTL + GetEffectsList + IsStudio
print("\nPhase 2: ValidateDCTL & live effects verification")
_tmp_dctl = tempfile.mkdtemp(prefix="rct_val_dctl_")
try:
    _ok_f = os.path.join(_tmp_dctl, "good.dctl")
    _bad_f = os.path.join(_tmp_dctl, "bad.dctl")
    _inc_f = os.path.join(_tmp_dctl, "inc.dctl")
    with open(_ok_f, "w", encoding="utf-8") as f: f.write("__DEVICE__ float3 transform(int p_Width,int p_Height,int p_X,int p_Y,float p_R,float p_G,float p_B){return make_float3(p_R,p_G,p_B);}")
    with open(_bad_f, "w", encoding="utf-8") as f: f.write("INVALID")
    with open(_inc_f, "w", encoding="utf-8") as f: f.write('#include "helper.h"\n')
    class _ValResolve:
        def ValidateDCTL(self, src): return "syntax error" if "INVALID" in src else None
        def IsStudio(self): return False
        def GetEffectsList(self, mt="video"):
            return [{"category": "ofx", "id": "com.vendor.livefx", "name": "LiveFX"}] if mt == "video" else []
    _vr = _ValResolve()
    check("validate_dctl_file returns empty on valid DCTL", ns["validate_dctl_file"](_vr, _ok_f), "")
    check("validate_dctl_file surfaces compile error", "syntax error" in ns["validate_dctl_file"](_vr, _bad_f), True)
    check("validate_dctl_file skips local #include", "#include" in ns["validate_dctl_file"](_vr, _inc_f), True)
    _live, _st = ns["load_live_effects_info"](_vr)
    check("load_live_effects_info returns lower ids and is_studio", (_live, _st), ({"com.vendor.livefx"}, False))
    check("classify_plugin verifies live OFX even with cache=None",
          classify_plugin("com.vendor.livefx", None, nothing, live_effects=_live, is_studio=_st)["status"], "found")
    check("classify_plugin flags unavailable built-in on Free edition",
          classify_plugin("com.blackmagicdesign.resolvefx.filmgrain", None, nothing, live_effects=_live, is_studio=_st)["status"], "missing")
finally:
    shutil.rmtree(_tmp_dctl, ignore_errors=True)

# ---------------------------------------------------------------------------

print("")
if fails:
    print(f"RESULT: FAIL ({len(fails)} failed)")
    for f in fails:
        print(f"  - {f}")
    sys.exit(1)
print("RESULT: PASS")
sys.exit(0)
