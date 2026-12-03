"""The BIBFRAME side: read the identifiers out of a posted record and convert it to MARC
with the same bibframe2marc stylesheet util-service uses for the MARC preview."""
import os
import re
from concurrent.futures import ThreadPoolExecutor

from lxml import etree

import settings

NS = {
    "bf": "http://id.loc.gov/ontologies/bibframe/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "lclocal": "http://id.loc.gov/ontologies/lclocal/",
}
RDF_ABOUT = "{%s}about" % NS["rdf"]

# a FOLIO HRID (the 001, the last segment of the id.loc.gov instance URI): the old bib ids
# are digits only, the ones FOLIO and Marva mint are "in" + digits
HRID_RE = re.compile(r"^(in)?\d+$")
UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
VERSION_RE = re.compile(r"bibframe2marc_(\d+(?:\.\d+)*)\.xsl$", re.I)


class ConversionError(Exception):
    pass


def hrid_from(value):
    """'http://id.loc.gov/resources/instances/23412389' or '23412389' -> '23412389';
    None for anything that is not an HRID (an unposted record's eId, a blank)."""
    if value is None:
        return None
    last = str(value).strip().rstrip("/").rsplit("/", 1)[-1]
    return last if HRID_RE.match(last) else None


def parse(rdfxml):
    """Parse a record that came from a browser: no entities, no DTD, no network, and a
    DOCTYPE is refused outright (the same rules as util-service's safe_xslt.py)."""
    data = rdfxml.encode("utf-8") if isinstance(rdfxml, str) else rdfxml
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, dtd_validation=False,
                             attribute_defaults=False, no_network=True, huge_tree=False)
    try:
        doc = etree.fromstring(data, parser).getroottree()
    except etree.XMLSyntaxError as e:
        raise ValueError(f"rdfxml is not well-formed XML: {e}") from e
    info = doc.docinfo
    if info.doctype or info.internalDTD is not None or info.externalDTD is not None:
        raise ValueError("rdfxml must not carry a DOCTYPE")
    return doc


def identifiers(rdfxml):
    """What ties a posted record to FOLIO: the HRID from the Instance URI, the LCCN, the
    FOLIO UUIDs a record that came out of FOLIO carries in its 999 ff, and the eId."""
    root = parse(rdfxml).getroot()
    out = {"instanceUri": None, "hrid": None, "lccn": None, "eId": None,
           "folioInstanceId": None, "folioSrsId": None}

    instance = root.find("bf:Instance", NS)
    if instance is not None:
        out["instanceUri"] = instance.get(RDF_ABOUT) or ""
        out["hrid"] = hrid_from(out["instanceUri"])
        for lccn in instance.iterfind("bf:identifiedBy/bf:Lccn", NS):
            # an Lccn with a status is a cancelled one
            if lccn.find("bf:status", NS) is None:
                value = (lccn.findtext("rdf:value", "", NS) or "").strip()
                if value:
                    out["lccn"] = value
                    break

    if not out["lccn"]:
        out["lccn"] = (root.findtext(".//lclocal:lccn", "", NS) or "").strip() or None
    out["eId"] = (root.findtext(".//lclocal:eid", "", NS) or "").strip() or None

    for d999 in root.iterfind(".//lclocal:d999", NS):
        text = d999.text or ""
        i = re.search(r"\$i\s*(%s)" % UUID, text)
        s = re.search(r"\$s\s*(%s)" % UUID, text)
        if i:
            out["folioInstanceId"] = i.group(1).lower()
            out["folioSrsId"] = s.group(1).lower() if s else None
            break
    return out


def stylesheet_path():
    """The stylesheet to convert with: the one named, or the highest version in the directory."""
    if settings.BF2MARC_XSL:
        return settings.BF2MARC_XSL
    best = None
    try:
        names = os.listdir(settings.BF2MARC_DIR)
    except OSError:
        return None
    for name in names:
        m = VERSION_RE.search(name)
        if m:
            version = tuple(int(p) for p in m.group(1).split("."))
            if best is None or version > best[0]:
                best = (version, name)
    return os.path.join(settings.BF2MARC_DIR, best[1]) if best else None


def stylesheet_version(path):
    m = VERSION_RE.search(os.path.basename(path or ""))
    return m.group(1) if m else os.path.basename(path or "") or None


class Converter:
    """BIBFRAME RDF/XML -> MARCXML. The stylesheet is 2 MB, so it is compiled once and kept;
    every conversion runs on one thread, the one that compiled it. It is compiled again when
    the file changes, so the stylesheet can be updated without a restart."""

    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bf2marc")
        self._compiled = None  # (path, mtime, transform)

    def _transform(self):
        path = stylesheet_path()
        if not path or not os.path.isfile(path):
            raise ConversionError(f"no bibframe2marc stylesheet in {settings.BF2MARC_DIR}")
        mtime = os.path.getmtime(path)
        if self._compiled and self._compiled[:2] == (path, mtime):
            return self._compiled[2], path
        try:
            sheet = etree.parse(path, etree.XMLParser(no_network=True))
            transform = etree.XSLT(sheet, access_control=etree.XSLTAccessControl.DENY_ALL)
        except (OSError, etree.Error) as e:
            raise ConversionError(f"could not load {path}: {e}") from e
        self._compiled = (path, mtime, transform)
        return transform, path

    def _convert(self, rdfxml):
        transform, path = self._transform()
        try:
            result = transform(parse(rdfxml))
        except ValueError as e:
            raise ConversionError(str(e)) from e
        except etree.XSLTError as e:
            raise ConversionError(f"bibframe2marc failed: {e}") from e
        marcxml = bytes(result)
        if not marcxml.strip():
            raise ConversionError("bibframe2marc produced nothing")
        return marcxml, stylesheet_version(path)

    def convert(self, rdfxml):
        """-> (MARCXML bytes, stylesheet version). Raises ConversionError."""
        return self._pool.submit(self._convert, rdfxml).result()
