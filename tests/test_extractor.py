"""PDF extraction test on a PDF that is drawn in the test."""

from pathlib import Path

import pymupdf

from cas_parser.extractor import extract_raw_pdf


def test_layers_and_annotations_keep_text_and_tables_clean(tmp_path: Path) -> None:
    form = pymupdf.open()
    form.new_page().insert_text((52, 62), "FORM COPY")

    document = pymupdf.open()
    page = document.new_page()
    layer = document.add_ocg("ENGLISH")
    hidden = document.add_ocg("HINDI", on=False)
    page.insert_text((50, 30), "Holdings")
    page.insert_text((52, 30), "LAYER", oc=layer)
    page.insert_text((90, 30.5), "COPY", oc=layer)
    # Borders come as lines and as thin filled rectangles.
    for y in (50, 70, 90):
        page.draw_line((50, y), (250, y))
    # The hidden layer holds the stroke that joins the two parts of the left border.
    strokes = {50: 0, 52.2: hidden, 54.4: 0, 150: 0, 154.4: 0, 250: 0}
    for x, oc in strokes.items():
        page.draw_rect((x, 50, x + 0.5, 90), color=None, fill=(0, 0, 0), oc=oc)
    # pdfplumber reads a slanted line as vertical, so the first one joins the middle
    # border. NSDL draws several of them in one path.
    shape = page.new_shape()
    shape.draw_line((152.2, 120), (170, 140))
    shape.draw_line((180, 120), (190, 140))
    shape.finish()
    shape.commit()
    for point, text in {
        (60, 62): "ISIN",
        (160, 62): "Value",
        (60, 82): "INF000000001",
        (160, 82): "1,000.00",
    }.items():
        page.insert_text(point, text, fontsize=8)
    page.show_pdf_page(page.rect, form, 0, oc=layer)
    page.add_freetext_annot((50, 200, 200, 230), "Signature valid")
    path = tmp_path / "layers.pdf"
    document.save(path)

    [extracted] = extract_raw_pdf(path, None)["pages"]

    assert extracted["text"] == "Holdings\nISIN Value\nINF000000001 1,000.00"
    assert extracted["tables"] == [[["ISIN", "Value"], ["INF000000001", "1,000.00"]]]
    assert extracted["layer_text"] == {"ENGLISH": "LAYER COPY\nFORM COPY"}
