"""Raw PDF extraction utilities.

This module is intentionally source-agnostic. It only handles:
- encrypted PDF detection/decryption (depository CAS PDFs are password
  protected — the password is the holder's PAN),
- metadata extraction,
- page-level text/word/table extraction,
- dropping optional-content (layer) characters — see `_outside_optional_content`.

CAS-specific parsing and normalization live under cas_parser/parsers/.
"""

import io
from pathlib import Path
from typing import Any, NamedTuple, TypedDict

lazy import pdfplumber
lazy import pymupdf
lazy from pypdf import PdfReader, PdfWriter


def metadata_from_pypdf(reader: PdfReader) -> dict[str, str]:
    """Return normalized PDF metadata as string key/value pairs.

    Args:
        reader: Initialized `PdfReader` instance.

    Returns:
        Metadata dictionary with string keys and string values.
    """
    raw_metadata = reader.metadata or {}
    metadata: dict[str, str] = {}
    for key, value in raw_metadata.items():
        metadata[str(key)] = "" if value is None else str(value)
    return metadata


def is_pdf_encrypted(pdf_path: Path) -> bool:
    """Check whether a PDF requires a password.

    Args:
        pdf_path: Path to input PDF.

    Returns:
        True if the PDF is encrypted, else False.
    """
    reader = PdfReader(str(pdf_path))
    return bool(reader.is_encrypted)


def _decrypt_with_candidates(reader: PdfReader, passwords: list[str]) -> None:
    """Try each candidate password in order until one decrypts the reader.

    CAS password conventions vary slightly (PAN as entered vs uppercased), so
    the caller passes a list and the first one that works wins.

    Args:
        reader: Encrypted `PdfReader` instance.
        passwords: Candidate passwords to try in order.

    Raises:
        ValueError: If no candidate decrypts the PDF.
    """
    for password in passwords:
        if password and reader.decrypt(password) != 0:
            return
    raise ValueError("Failed to decrypt PDF. Check the password.")


class PreparedPdf(NamedTuple):
    """A (possibly encrypted) PDF readied for extraction.

    Attributes:
        pdf_bytes: Decrypted in-memory PDF bytes, or None when the input was not
            encrypted (in that case read it from disk directly).
        is_encrypted: Whether the source PDF was encrypted.
        was_decrypted: Whether decryption was performed.
        metadata: Normalized pypdf document metadata.
    """

    pdf_bytes: bytes | None
    is_encrypted: bool
    was_decrypted: bool
    metadata: dict[str, str]


def prepare_pdf_bytes_if_encrypted(
    pdf_path: Path, passwords: list[str] | None
) -> PreparedPdf:
    """Decrypt an encrypted PDF, returning in-memory bytes plus metadata.

    Args:
        pdf_path: Path to input PDF.
        passwords: Candidate passwords for encrypted PDFs (tried in order).

    Returns:
        A `PreparedPdf`; its `pdf_bytes` is None for non-encrypted inputs.

    Raises:
        ValueError: If the PDF is encrypted and no candidate password works.
    """
    reader = PdfReader(str(pdf_path))

    if not reader.is_encrypted:
        return PreparedPdf(
            pdf_bytes=None,
            is_encrypted=False,
            was_decrypted=False,
            metadata=metadata_from_pypdf(reader),
        )

    if not passwords:
        raise ValueError("PDF is encrypted. Password is required.")

    _decrypt_with_candidates(reader, passwords)

    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)

    buffer = io.BytesIO()
    writer.write(buffer)

    return PreparedPdf(
        pdf_bytes=buffer.getvalue(),
        is_encrypted=True,
        was_decrypted=True,
        metadata=metadata_from_pypdf(reader),
    )


# Marked-content tag pdfplumber assigns to objects drawn inside a
# ``/OC ... BDC`` block, i.e. optional content belonging to a layer (OCG).
_OPTIONAL_CONTENT_TAG = "OC"


def _outside_optional_content(obj: dict[str, Any]) -> bool:
    """Keep every object except characters drawn inside an optional-content layer.

    Bilingual NSDL statements (from late 2026) draw each heading three times: a
    plain, unlayered English copy (in the legacy wording) plus copies inside
    ``ENGLISH`` and ``HINDI`` optional-content groups, of which a viewer shows only
    one. pdfplumber ignores layer visibility, so the copies overlap and extract as
    interleaved text. Dropping layered *characters* keeps the unlayered copy;
    layered lines/rects are kept so table geometry is unaffected. PDFs without
    optional content are unaffected.

    Args:
        obj: A pdfplumber layout object dict.

    Returns:
        False for a character inside optional content, else True.
    """
    return not (
        obj.get("object_type") == "char" and obj.get("tag") == _OPTIONAL_CONTENT_TAG
    )


# Two spans whose top edges differ by more than this (PDF points) are on
# different lines when rebuilding layer text.
_LINE_TOLERANCE = 2.0

type _Point = tuple[float, float]
type _Rect = tuple[float, float, float, float]


class TraceSpan(TypedDict):
    """The fields of a PyMuPDF ``page.get_texttrace()`` span that we read.

    The real span carries more keys (font, color, opacity, ...); only these are
    used to rebuild per-layer text.
    """

    layer: str  # optional-content layer name; "" for unlayered content
    bbox: _Rect
    chars: list[tuple[int, int, _Point, _Rect]]  # (unicode, glyph, origin, bbox)


def layer_text_from_spans(spans: list[TraceSpan]) -> dict[str, str]:
    """Rebuild per-layer text from PyMuPDF text-trace spans.

    Optional-content characters are dropped from the main page text (see
    `_outside_optional_content`); some strings exist *only* inside a layer (e.g.
    the bilingual NSDL statement-period line), so each layer's text is kept
    separately. Spans are taken in content-stream order, joined with a space on
    the same line and a newline when the top edge moves.

    Args:
        spans: ``page.get_texttrace()`` output (each with ``layer``, ``bbox``,
            ``chars``).

    Returns:
        ``{layer_name: text}`` for every non-empty layer; unlayered spans are
        ignored (they are already in the page text).
    """
    lines: dict[str, list[list[str]]] = {}
    last_top: dict[str, float] = {}
    for span in spans:
        layer = span["layer"]
        if not layer:
            continue
        text = "".join(chr(char[0]) for char in span["chars"])
        if not text.strip():
            continue
        top = float(span["bbox"][1])
        layer_lines = lines.setdefault(layer, [])
        if not layer_lines or abs(top - last_top[layer]) > _LINE_TOLERANCE:
            layer_lines.append([])
        layer_lines[-1].append(text.strip())
        last_top[layer] = top
    return {
        layer: "\n".join(" ".join(parts) for parts in layer_lines)
        for layer, layer_lines in lines.items()
    }


def extract_raw_pdf(pdf_path: Path, passwords: list[str] | None) -> dict[str, Any]:
    """Extract raw document structure used by parser modules.

    Args:
        pdf_path: Path to input PDF.
        passwords: Candidate passwords used only if the PDF is encrypted.

    Returns:
        Raw extraction dictionary with metadata and per-page content.
    """
    prepared = prepare_pdf_bytes_if_encrypted(pdf_path, passwords)

    document: dict[str, Any] = {
        "file": pdf_path.name,
        "source": "pdfplumber+pymupdf+pypdf",
        "metadata": {"pypdf": prepared.metadata},
        "encryption": {
            "is_encrypted": prepared.is_encrypted,
            "was_decrypted": prepared.was_decrypted,
        },
        "pages": [],
    }

    if prepared.pdf_bytes is None:
        plumber_context = pdfplumber.open(str(pdf_path))
        fitz_context = pymupdf.open(str(pdf_path))
    else:
        plumber_context = pdfplumber.open(io.BytesIO(prepared.pdf_bytes))
        fitz_context = pymupdf.open(stream=prepared.pdf_bytes, filetype="pdf")

    with plumber_context as plumber_doc, fitz_context as fitz_doc:
        document["page_count"] = len(plumber_doc.pages)
        document["metadata"]["pymupdf"] = fitz_doc.metadata

        for page_index, raw_page in enumerate(plumber_doc.pages):
            page = raw_page.filter(_outside_optional_content)
            layer_text = layer_text_from_spans(fitz_doc[page_index].get_texttrace())
            document["pages"].append(
                {
                    "page_number": page_index + 1,
                    "width": page.width,
                    "height": page.height,
                    "text": page.extract_text() or "",
                    "words": page.extract_words() or [],
                    "tables": page.extract_tables() or [],
                    "layer_text": layer_text,
                }
            )

    return document


__all__ = [
    "PreparedPdf",
    "TraceSpan",
    "extract_raw_pdf",
    "is_pdf_encrypted",
    "layer_text_from_spans",
    "metadata_from_pypdf",
    "prepare_pdf_bytes_if_encrypted",
]
