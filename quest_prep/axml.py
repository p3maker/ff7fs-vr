"""Read, edit and write Android binary XML (AXML), such as a compiled AndroidManifest.xml.

apktool decodes and rebuilds the whole APK with aapt2, which does not run on the Quest. This module
edits the compiled manifest directly: it decodes the chunks into a small element tree, keeps every
attribute's resource id and typed value as they were, and encodes the tree again with a new string
pool and resource map. resources.arsc and res/ are left untouched.

Attribute names are pooled per (name, resource id): the protected 1.0.28 manifest names two
different attributes "value" (0x01010024 and 0x01010025); Android reads only the id, so both are
kept. New attributes are inserted in resource-id order, which the framework's attribute lookup
expects.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

ANDROID_NS = "http://schemas.android.com/apk/res/android"

RES_STRING_POOL, RES_XML, RES_XML_RESOURCE_MAP = 0x0001, 0x0003, 0x0180
XML_START_NS, XML_END_NS, XML_START_EL, XML_END_EL, XML_CDATA = 0x0100, 0x0101, 0x0102, 0x0103, 0x0104
UTF8_FLAG = 0x100
NO_INDEX = 0xFFFFFFFF

TYPE_REFERENCE, TYPE_STRING, TYPE_INT_DEC, TYPE_INT_HEX, TYPE_INT_BOOLEAN = 0x01, 0x03, 0x10, 0x11, 0x12

# android: attributes the FF7FS edits add (framework resource ids, android.R.attr).
ANDROID_ATTR_IDS = {
    "name": 0x01010003, "debuggable": 0x0101000F, "authorities": 0x01010018, "value": 0x01010024,
    "required": 0x0101028E, "isGame": 0x010103F4, "usesCleartextTraffic": 0x010104EC,
    "version": 0x01010519, "appCategory": 0x01010545,
}


@dataclass
class Attr:
    ns: str | None
    name: str
    res_id: int | None
    raw: str | None          # raw string value (kept for strings), None otherwise
    vtype: int
    data: int | str          # str when vtype == TYPE_STRING

    @property
    def value(self):
        return self.data


@dataclass
class Element:
    name: str
    ns: str | None = None
    attrs: list[Attr] = field(default_factory=list)
    children: list["Element"] = field(default_factory=list)
    line: int = 0
    end_line: int = 0
    comment: str | None = None

    # -- queries
    def attr(self, name: str, ns: str | None = ANDROID_NS) -> Attr | None:
        return next((a for a in self.attrs if a.name == name and a.ns == ns), None)

    def get(self, name: str, ns: str | None = ANDROID_NS):
        a = self.attr(name, ns)
        return None if a is None else a.data

    def find_all(self, name: str) -> list["Element"]:
        return [c for c in self.children if c.name == name]

    def iter(self):
        yield self
        for c in self.children:
            yield from c.iter()

    # -- edits
    def set(self, name: str, value, ns: str | None = ANDROID_NS, res_id: int | None = None) -> None:
        """Set (or add) an attribute: str -> string, bool -> boolean, int -> decimal integer."""
        if isinstance(value, bool):
            vtype, data, raw = TYPE_INT_BOOLEAN, (0xFFFFFFFF if value else 0), None
        elif isinstance(value, int):
            vtype, data, raw = TYPE_INT_DEC, value & 0xFFFFFFFF, None
        else:
            vtype, data, raw = TYPE_STRING, str(value), str(value)
        existing = self.attr(name, ns)
        if existing is not None:
            existing.vtype, existing.data, existing.raw = vtype, data, raw
            return
        if res_id is None and ns == ANDROID_NS:
            res_id = ANDROID_ATTR_IDS[name]
        new = Attr(ns, name, res_id, raw, vtype, data)
        if res_id is None:
            self.attrs.append(new)
            return
        # Keep attributes with ids in ascending id order (the framework walks them in that order).
        at = len(self.attrs)
        for i, a in enumerate(self.attrs):
            if a.res_id is not None and a.res_id > res_id:
                at = i
                break
        else:
            ids = [i for i, a in enumerate(self.attrs) if a.res_id is not None]
            at = ids[-1] + 1 if ids else len(self.attrs)
        self.attrs.insert(at, new)

    def remove_attr(self, name: str, ns: str | None = ANDROID_NS) -> bool:
        before = len(self.attrs)
        self.attrs = [a for a in self.attrs if not (a.name == name and a.ns == ns)]
        return len(self.attrs) != before


def new_element(tag: str, line: int = 0, /, **android_attrs) -> Element:
    """A new element; keyword arguments become android: attributes (see Element.set)."""
    el = Element(tag, line=line, end_line=line)
    for k, v in android_attrs.items():
        el.set(k, v)
    return el


@dataclass
class Document:
    namespaces: list[tuple[str, str, int]]  # (prefix, uri, line)
    root: Element


# ---------------------------------------------------------------------------- decode

def _read_pool(buf: bytes, off: int) -> list[str]:
    _, hsize, _, count, _styles, flags, strings_start, _ = struct.unpack_from("<HHIIIIII", buf, off)
    offsets = struct.unpack_from(f"<{count}I", buf, off + hsize)
    base = off + strings_start
    utf8 = bool(flags & UTF8_FLAG)
    out = []
    for o in offsets:
        p = base + o
        if utf8:
            n = buf[p]; p += 1
            if n & 0x80:
                p += 1
            n = buf[p]; p += 1
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p]; p += 1
            out.append(buf[p:p + n].decode("utf-8"))
        else:
            n = struct.unpack_from("<H", buf, p)[0]; p += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", buf, p)[0]; p += 2
            out.append(buf[p:p + 2 * n].decode("utf-16-le"))
    return out


def decode(buf: bytes) -> Document:
    rtype, hsize, size = struct.unpack_from("<HHI", buf, 0)
    if rtype != RES_XML or size != len(buf):
        raise ValueError("not an Android binary XML document")
    strings: list[str] = []
    res_ids: list[int] = []
    namespaces: list[tuple[str, str, int]] = []
    stack: list[Element] = []
    root: Element | None = None
    off = hsize

    def s(i: int) -> str | None:
        return None if i == NO_INDEX else strings[i]

    while off < len(buf):
        ctype, chsize, csize = struct.unpack_from("<HHI", buf, off)
        if ctype == RES_STRING_POOL:
            strings = _read_pool(buf, off)
        elif ctype == RES_XML_RESOURCE_MAP:
            res_ids = list(struct.unpack_from(f"<{(csize - chsize) // 4}I", buf, off + chsize))
        elif ctype in (XML_START_NS, XML_END_NS, XML_START_EL, XML_END_EL, XML_CDATA):
            line, comment = struct.unpack_from("<II", buf, off + 8)
            ext = off + chsize
            if ctype == XML_START_NS:
                prefix, uri = struct.unpack_from("<II", buf, ext)
                namespaces.append((s(prefix), s(uri), line))
            elif ctype == XML_START_EL:
                ns, name, a_start, a_size, a_count = struct.unpack_from("<IIHHH", buf, ext)
                el = Element(s(name), s(ns), line=line, comment=s(comment))
                for i in range(a_count):
                    p = ext + a_start + i * a_size
                    a_ns, a_name, a_raw, _vsize, _res0, vtype, vdata = struct.unpack_from("<IIIHBBI", buf, p)
                    rid = res_ids[a_name] if a_name < len(res_ids) and res_ids[a_name] else None
                    data = strings[vdata] if vtype == TYPE_STRING else vdata
                    el.attrs.append(Attr(s(a_ns), strings[a_name], rid, s(a_raw), vtype, data))
                if stack:
                    stack[-1].children.append(el)
                else:
                    root = el
                stack.append(el)
            elif ctype == XML_END_EL:
                stack.pop().end_line = line
            elif ctype == XML_CDATA:
                raise ValueError("CDATA in a manifest is not supported")
        else:
            raise ValueError(f"unexpected AXML chunk 0x{ctype:04x} at {off}")
        off += csize
    if root is None:
        raise ValueError("AXML without a root element")
    return Document(namespaces, root)


# ---------------------------------------------------------------------------- encode

def _pool_chunk(strings: list[str]) -> bytes:
    data = bytearray()
    offsets = []
    for st in strings:
        offsets.append(len(data))
        units = len(st.encode("utf-16-le")) // 2
        if units > 0x7FFF:
            data += struct.pack("<HH", 0x8000 | (units >> 16), units & 0xFFFF)
        else:
            data += struct.pack("<H", units)
        data += st.encode("utf-16-le") + b"\x00\x00"
    while len(data) % 4:
        data += b"\x00"
    hsize = 28
    strings_start = hsize + 4 * len(strings)
    size = strings_start + len(data)
    return (struct.pack("<HHIIIIII", RES_STRING_POOL, hsize, size, len(strings), 0, 0, strings_start, 0)
            + struct.pack(f"<{len(strings)}I", *offsets) + bytes(data))


def encode(doc: Document) -> bytes:
    # Attribute names with a resource id come first, one pool entry per (name, id), in the order
    # of the resource map; every other string follows.
    id_keys: list[tuple[str, int]] = []
    for el in doc.root.iter():
        for a in el.attrs:
            if a.res_id is not None and (a.name, a.res_id) not in id_keys:
                id_keys.append((a.name, a.res_id))
    id_keys.sort(key=lambda k: k[1])
    strings = [k[0] for k in id_keys]
    id_index = {k: i for i, k in enumerate(id_keys)}
    plain_index: dict[str, int] = {}

    def plain(st: str | None) -> int:
        if st is None:
            return NO_INDEX
        if st not in plain_index:
            plain_index[st] = len(strings)
            strings.append(st)
        return plain_index[st]

    nodes = bytearray()

    def node(ctype: int, line: int, comment: str | None, ext: bytes) -> None:
        nodes.extend(struct.pack("<HHIII", ctype, 16, 16 + len(ext), line, plain(comment)) + ext)

    for prefix, uri, line in doc.namespaces:
        node(XML_START_NS, line, None, struct.pack("<II", plain(prefix), plain(uri)))

    def emit(el: Element) -> None:
        attr_bytes = bytearray()
        id_i = class_i = style_i = 0
        for i, a in enumerate(el.attrs, 1):
            name_i = id_index[(a.name, a.res_id)] if a.res_id is not None else plain(a.name)
            data = plain(a.data) if a.vtype == TYPE_STRING else a.data
            attr_bytes += struct.pack("<IIIHBBI", plain(a.ns), name_i, plain(a.raw), 8, 0, a.vtype, data)
            if a.ns is None and a.name in ("id", "class", "style"):
                id_i, class_i, style_i = (i if a.name == "id" else id_i, i if a.name == "class" else class_i,
                                          i if a.name == "style" else style_i)
        ext = struct.pack("<IIHHHHHH", plain(el.ns), plain(el.name), 20, 20, len(el.attrs), id_i, class_i, style_i)
        node(XML_START_EL, el.line, el.comment, ext + bytes(attr_bytes))
        for c in el.children:
            emit(c)
        node(XML_END_EL, el.end_line, None, struct.pack("<II", plain(el.ns), plain(el.name)))

    emit(doc.root)
    for prefix, uri, line in reversed(doc.namespaces):
        node(XML_END_NS, line, None, struct.pack("<II", plain(prefix), plain(uri)))

    pool = _pool_chunk(strings)
    resmap = struct.pack("<HHI", RES_XML_RESOURCE_MAP, 8, 8 + 4 * len(id_keys)) + struct.pack(
        f"<{len(id_keys)}I", *(k[1] for k in id_keys))
    body = pool + resmap + bytes(nodes)
    return struct.pack("<HHI", RES_XML, 8, 8 + len(body)) + body
