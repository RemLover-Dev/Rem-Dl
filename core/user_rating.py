"""User star rating / comment / colour label, DB-first + XMP sidecar.

This is the *user's* 0-5 star rating. It is deliberately named apart
from the content ``rating`` (safe/sensitive/questionable/explicit)
that the downloaders store and the rating filters fail closed on;
the two never share a field, a filter, or a code path.

Persistence choice (researched 2026-12-31): the database row is the
source of truth for sort/filter, and the same values are mirrored
to an XMP sidecar (``<file>.xmp`` next to the image, darktable
style, so ``a.jpg`` and ``a.png`` never share one) using the
standard properties other tools read: ``xmp:Rating`` (0-5, 0 =
unrated), ``xmp:Label`` (colour name) and ``dc:description``
(comment). The original image file is never opened for writing:
embedding XMP/EXIF into JPEG/PNG/WebP/JXL originals (piexif is
MIT but JPEG/WebP-only and unmaintained since 2015; pyexiv2 is GPL
and cannot ship in this MIT app; exiftool is an external binary)
risks corrupting or re-encoding the very files the viewer works
hard to present bit-exact. A sidecar is non-destructive, portable
(Lightroom/Bridge/darktable/digiKam read these properties), and
removable without touching the image.

Sidecar writes preserve unrelated properties already in the file:
the packet is parsed and only our three properties are set or
removed. An unparseable existing sidecar is left exactly as found
(the DB save still succeeds and the caller reports the sidecar
failure) rather than overwritten.
"""
import os
import tempfile
import xml.etree.ElementTree as ET

# Colour labels: stored lowercase, written to XMP capitalised the
# way Lightroom's label set spells them so the colour shows there.
COLOR_LABELS = ("red", "yellow", "green", "blue", "purple", "pink")
MAX_COMMENT_LEN = 2000

_XMP_NS = "http://ns.adobe.com/xap/1.0/"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_XML_NS = "http://www.w3.org/XML/1998/namespace"

ET.register_namespace("x", "adobe:ns:meta/")
ET.register_namespace("rdf", _RDF_NS)
ET.register_namespace("xmp", _XMP_NS)
ET.register_namespace("dc", _DC_NS)


def validate_stars(value):
    """int 0..5 or None when invalid. Bools and float strings are
    rejected: a rating is a whole star count, never a guess."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or not 0 <= value <= 5:
        return None
    return value


def validate_label(value):
    """'' (none) or a known colour label, else None."""
    if not isinstance(value, str):
        return None
    label = value.strip().lower()
    if label == "" or label in COLOR_LABELS:
        return label
    return None


def validate_comment(value):
    """Comment text (stripped, length-capped) or None when invalid."""
    if not isinstance(value, str):
        return None
    comment = value.strip()
    if len(comment) > MAX_COMMENT_LEN:
        return None
    return comment


def sidecar_path(filepath):
    return filepath + ".xmp" if filepath else ""


def _description_element(desc):
    return desc.find(f"{{{_DC_NS}}}description")


def read_sidecar(filepath):
    """{'user_rating', 'user_comment', 'color_label'} from the XMP
    sidecar, or None when there is no readable sidecar. Values are
    validated/clamped the same way writes are; a foreign Rating of
    -1 (rejected) or 4.5 reads as unrated rather than inventing
    stars this app did not assign."""
    path = sidecar_path(filepath)
    if not path or not os.path.isfile(path):
        return None
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    out = {"user_rating": 0, "user_comment": "", "color_label": ""}
    for desc in root.iter(f"{{{_RDF_NS}}}Description"):
        rating = desc.get(f"{{{_XMP_NS}}}Rating")
        if rating is None:
            el = desc.find(f"{{{_XMP_NS}}}Rating")
            rating = el.text if el is not None else None
        if rating is not None:
            try:
                stars = validate_stars(int(float(rating)))
            except (TypeError, ValueError):
                stars = None
            if stars is not None:
                out["user_rating"] = stars
        label = desc.get(f"{{{_XMP_NS}}}Label")
        if label is None:
            el = desc.find(f"{{{_XMP_NS}}}Label")
            label = el.text if el is not None else None
        if label:
            known = validate_label(label)
            if known:
                out["color_label"] = known
        desc_el = _description_element(desc)
        if desc_el is not None:
            for li in desc_el.iter(f"{{{_RDF_NS}}}li"):
                if li.text and li.text.strip():
                    out["user_comment"] = li.text.strip()[:MAX_COMMENT_LEN]
                    break
    if not (out["user_rating"] or out["user_comment"] or out["color_label"]):
        return None
    return out


def _new_packet():
    root = ET.Element("{adobe:ns:meta/}xmpmeta")
    rdf = ET.SubElement(root, f"{{{_RDF_NS}}}RDF")
    ET.SubElement(rdf, f"{{{_RDF_NS}}}Description",
                  {f"{{{_RDF_NS}}}about": ""})
    return root


def write_sidecar(filepath, stars, comment, label):
    """Mirror the values into ``<file>.xmp``. Returns True when the
    sidecar now holds them, False when it could not be written
    (unparseable existing packet, read-only folder, ...). The
    image itself is never touched. Clearing everything removes our
    properties; a sidecar that did not exist is not created just
    to say "unrated"."""
    path = sidecar_path(filepath)
    if not path:
        return False
    exists = os.path.isfile(path)
    if not exists and not (stars or comment or label):
        return True
    try:
        root = ET.parse(path).getroot() if exists else _new_packet()
    except (OSError, ET.ParseError):
        return False
    desc = root.find(f".//{{{_RDF_NS}}}Description")
    if desc is None:
        rdf = root.find(f".//{{{_RDF_NS}}}RDF")
        if rdf is None:
            return False
        desc = ET.SubElement(rdf, f"{{{_RDF_NS}}}Description",
                             {f"{{{_RDF_NS}}}about": ""})
    # xmp:Rating as an attribute (the form Lightroom writes); drop
    # any element form so the two never disagree.
    for el in desc.findall(f"{{{_XMP_NS}}}Rating"):
        desc.remove(el)
    desc.set(f"{{{_XMP_NS}}}Rating", str(stars))
    for el in desc.findall(f"{{{_XMP_NS}}}Label"):
        desc.remove(el)
    if label:
        desc.set(f"{{{_XMP_NS}}}Label", label.capitalize())
    else:
        desc.attrib.pop(f"{{{_XMP_NS}}}Label", None)
    old = _description_element(desc)
    if old is not None:
        desc.remove(old)
    if comment:
        dc = ET.SubElement(desc, f"{{{_DC_NS}}}description")
        alt = ET.SubElement(dc, f"{{{_RDF_NS}}}Alt")
        li = ET.SubElement(alt, f"{{{_RDF_NS}}}li",
                           {f"{{{_XML_NS}}}lang": "x-default"})
        li.text = comment
    try:
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        directory = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".rems-xmp-",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        return False
    return True
