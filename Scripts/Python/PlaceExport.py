"""Export a Roblox .rbxlx / .rbxmx file as a folder tree with decompiled scripts.

Every instance becomes a folder named after it, in the same place in the tree.
Scripts become .luau files in their parent's folder (Rojo-style names):

    Script       -> Name.server.luau
    LocalScript  -> Name.client.luau
    ModuleScript -> Name.luau

A script that has children also gets a folder "Name" holding them. Optionally a
copy of the place is written with every script's Source replaced by the
decompiled code.

A script's Source may hold Luau bytecode as raw bytes (not valid XML, which is
why the file is read leniently) or as base64; either is decompiled. Plain
source is written as is.

CLI:  python PlaceExport.py place.rbxlx [out_dir] [--engine luna.so]
                            [--no-rbxlx] [--skip-empty]
"""

import base64
import binascii
import hashlib
import os
import re
import sys
import xml.etree.ElementTree as ET

SCRIPT_EXT = {"Script": ".server.luau", "LocalScript": ".client.luau", "ModuleScript": ".luau"}
PLACE_EXTS = (".rbxlx", ".rbxmx")

# Bytes XML 1.0 can't carry (and \r, which parsers rewrite) are mapped into a
# private-use block before parsing, then mapped back when Source is read.
_PUA = 0xF700
_XML_BAD = set(range(0x20)) - {0x09, 0x0A}
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

ET.register_namespace("xmime", "http://www.w3.org/2005/05/xmlmime")
ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")


class PlaceError(Exception):
    pass


class Node:
    __slots__ = ("cls", "name", "element", "source_el", "children", "has_script")

    def __init__(self, element):
        self.element = element
        self.cls = element.get("class", "Instance")
        self.name = self.cls
        self.source_el = None
        self.children = []
        props = element.find("Properties")
        if props is not None:
            for p in props:
                pname = p.get("name")
                if pname == "Name" and p.text is not None:
                    self.name = _restore_text(p.text)
                elif pname == "Source":
                    self.source_el = p

    @property
    def is_script(self):
        return self.cls in SCRIPT_EXT or self.source_el is not None


# ---------- lenient reading ----------

def _prepare_xml(raw):
    text = raw.decode("utf-8", "surrogateescape")
    if text.startswith("﻿"):
        text = text[1:]

    def ref(m):
        n = int(m.group(2), 16) if m.group(1) else int(m.group(2))
        return chr(_PUA + n) if n in _XML_BAD or n == 0x0D else m.group(0)

    text = re.sub(r"&#(x)?([0-9a-fA-F]+);", ref, text)
    table = {c: _PUA + c for c in _XML_BAD}
    table[0x0D] = _PUA + 0x0D
    text = text.translate(table)
    # Undecodable bytes (surrogateescape) -> private-use as well.
    return re.sub(r"[\udc80-\udcff]", lambda m: chr(_PUA + (ord(m.group(0)) - 0xDC00)), text)


def _restore_bytes(text):
    out = bytearray()
    for ch in text:
        o = ord(ch)
        if _PUA <= o <= _PUA + 0xFF:
            out.append(o - _PUA)
        else:
            out += ch.encode("utf-8")
    return bytes(out)


def _restore_text(text):
    return _restore_bytes(text).decode("utf-8", "replace")


def parse_place(path):
    """Return (ElementTree, [root Nodes])."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise PlaceError(f"could not read {path}: {e}") from None
    if raw[:8] == b"<roblox!":
        raise PlaceError("this is a binary .rbxl/.rbxm file; save it as .rbxlx/.rbxmx (XML) first")
    try:
        root = ET.fromstring(_prepare_xml(raw))
    except ET.ParseError as e:
        raise PlaceError(f"not a valid .rbxlx/.rbxmx file: {e}") from None
    if root.tag != "roblox":
        raise PlaceError("not a Roblox XML file (missing <roblox> root)")

    def build(el):
        node = Node(el)
        node.children = [build(c) for c in el.findall("Item")]
        node.has_script = node.is_script or any(c.has_script for c in node.children)
        return node

    return ET.ElementTree(root), [build(el) for el in root.findall("Item")]


def walk(nodes):
    for n in nodes:
        yield n
        yield from walk(n.children)


# ---------- bytecode detection ----------

def _looks_binary(data):
    if data[:4] == b"RSB1":
        return True
    if any(b < 0x20 and b not in (9, 10, 13) for b in data[:512]):
        return True
    try:
        data[:512].decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start < len(data[:512]) - 4  # ignore a cut multibyte char at the end
    return False


def script_payload(node):
    """Return ("bytecode", bytes) | ("source", str) | ("empty", "")."""
    if node.source_el is None or not (node.source_el.text or "").strip():
        return "empty", ""
    data = _restore_bytes(node.source_el.text)
    if _looks_binary(data):
        return "bytecode", data
    compact = re.sub(rb"\s+", b"", data)
    if len(compact) >= 8 and re.fullmatch(rb"[A-Za-z0-9+/]+={0,2}", compact):
        try:
            decoded = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError):
            decoded = b""
        if decoded and _looks_binary(decoded):
            return "bytecode", decoded
    return "source", data.decode("utf-8", "replace")


# ---------- writing ----------

def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().rstrip(".")
    name = name[:100] or "_"
    if name.split(".")[0].upper() in _RESERVED:
        name += "_"
    return name


def _long(path):
    path = os.path.abspath(path)
    if os.name == "nt" and not path.startswith("\\\\?\\"):
        path = "\\\\?\\" + path
    return path


def _xml_safe(text):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", lambda m: "\\%d" % ord(m.group(0)), text)


class Report:
    def __init__(self):
        self.folders = self.scripts = self.decompiled = self.plain = self.empty = 0
        self.failed = []      # (path, error)
        self.files = []       # relative paths of written scripts
        self.cancelled = False
        self.root = self.place_out = None

    def summary(self):
        lines = [
            f"Output folder: {self.root}",
            f"Folders: {self.folders:,}   Scripts: {self.scripts:,}",
            f"  decompiled: {self.decompiled:,}   plain source: {self.plain:,}   "
            f"empty: {self.empty:,}   failed: {len(self.failed):,}",
        ]
        if self.place_out:
            lines.append(f"Decompiled place: {self.place_out}")
        if self.cancelled:
            lines.append("CANCELLED - output is incomplete")
        if self.failed:
            lines += ["", "Failed:"] + [f"  {p}: {e}" for p, e in self.failed]
        lines += ["", "Scripts:"] + [f"  {f}" for f in self.files]
        return "\n".join(lines)


def export_place(path, out_dir, decompile, write_place=True, skip_empty=False,
                 progress=None, cancel=None):
    """Export `path` into out_dir/<place name>/.

    decompile(bytes) -> str, raising on failure. progress(done, total, relpath)
    is called per script; cancel() returning True stops the export.
    """
    tree, roots = parse_place(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    report = Report()
    report.root = os.path.join(out_dir, safe_name(stem))
    os.makedirs(_long(report.root), exist_ok=True)

    total = sum(1 for n in walk(roots) if n.is_script)
    cache = {}

    def emit(nodes, folder, rel):
        used = set()
        for node in nodes:
            if report.cancelled:
                return
            if skip_empty and not node.has_script:
                continue
            base = safe_name(node.name)
            unique, i = base, 2
            while unique.lower() in used:
                unique, i = f"{base} ({i})", i + 1
            used.add(unique.lower())

            if node.is_script:
                fname = unique + SCRIPT_EXT.get(node.cls, ".luau")
                relpath = f"{rel}/{fname}" if rel else fname
                text = _script_text(node, relpath)
                with open(_long(os.path.join(folder, fname)), "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                if node.source_el is not None:
                    node.source_el.text = _xml_safe(text)
                report.scripts += 1
                report.files.append(relpath)
                if progress:
                    progress(report.scripts, total, relpath)
                if cancel and cancel():
                    report.cancelled = True
                    return
                if not node.children:
                    continue
            sub = os.path.join(folder, unique)
            os.makedirs(_long(sub), exist_ok=True)
            report.folders += 1
            emit(node.children, sub, f"{rel}/{unique}" if rel else unique)

    def _script_text(node, relpath):
        kind, payload = script_payload(node)
        if kind == "empty":
            report.empty += 1
            return "-- LunaUX: this script has no source or bytecode\n"
        if kind == "source":
            report.plain += 1
            return payload
        key = hashlib.sha1(payload).digest()
        if key not in cache:
            try:
                cache[key] = (True, decompile(payload))
            except Exception as e:  # engine errors come in many types
                cache[key] = (False, str(e) or type(e).__name__)
        ok, out = cache[key]
        if ok:
            report.decompiled += 1
            return out
        report.failed.append((relpath, out))
        return f"-- LunaUX: decompile failed: {out}\n"

    emit(roots, report.root, "")

    if write_place and not report.cancelled:
        ext = os.path.splitext(path)[1].lower() or ".rbxlx"
        report.place_out = os.path.join(out_dir, safe_name(stem) + ".decompiled" + ext)
        xml = ET.tostring(tree.getroot(), encoding="unicode")
        # Characters still mapped (e.g. \r in whitespace) go back as references
        # where XML allows them; anything else is dropped.
        xml = re.sub("[-]",
                     lambda m: {0x09: "&#9;", 0x0A: "&#10;", 0x0D: "&#13;"}.get(ord(m.group(0)) - _PUA, ""),
                     xml)
        with open(_long(report.place_out), "w", encoding="utf-8", newline="\n") as f:
            f.write(xml)
    return report


def main(argv):
    import argparse
    from LocalAPI import LunaError, LunaUXClient

    ap = argparse.ArgumentParser(description="Export a .rbxlx/.rbxmx as a folder tree with decompiled scripts.")
    ap.add_argument("place")
    ap.add_argument("out_dir", nargs="?", help="default: the place file's folder")
    ap.add_argument("--engine", help="path to luna.pyd / luna.so")
    ap.add_argument("--no-rbxlx", action="store_true", help="don't write the decompiled place copy")
    ap.add_argument("--skip-empty", action="store_true", help="skip folders that contain no scripts")
    args = ap.parse_args(argv)

    try:
        client = LunaUXClient(args.engine)
        report = export_place(
            args.place, args.out_dir or os.path.dirname(os.path.abspath(args.place)),
            lambda bc: client.decompile(bc), write_place=not args.no_rbxlx, skip_empty=args.skip_empty,
            progress=lambda d, t, p: print(f"[{d}/{t}] {p}", file=sys.stderr),
        )
    except (LunaError, PlaceError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(report.summary())
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main(sys.argv[1:]))
