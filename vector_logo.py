"""PDF and Illustrator (.ai) logos as pictures. An Illustrator file saved with PDF compatibility (Illustrator's
default) carries a PDF inside it, so both are read the same way."""
import io

AI_NO_PDF = ("That Illustrator file was saved without PDF compatibility, so it can't be read. "
             "Save it again with Create PDF Compatible File ticked, or save it as a PDF.")


def pdf_part(raw):
    """The PDF inside a PDF or Illustrator file; None when it isn't one. Raises ValueError for an Illustrator
    file saved without PDF compatibility."""
    raw = raw or b""
    if raw.startswith(b"%PDF"):
        return raw
    at = raw.find(b"%PDF-", 0, 4096)
    if at > 0:
        return raw[at:]
    if raw.startswith(b"%!PS-Adobe") and b"Illustrator" in raw[:2000]:
        raise ValueError(AI_NO_PDF)
    return None


def logo_png(raw, side=1600, margin=12):
    """First page as a PNG on a clear background, cut down to the artwork."""
    import fitz
    from PIL import Image
    pdf = pdf_part(raw)
    if pdf is None:
        raise ValueError("That isn't a PDF or Illustrator file.")
    doc = fitz.open(stream=pdf, filetype="pdf")
    if doc.page_count < 1:
        raise ValueError("That file has no pages.")
    pg = doc[0]
    zoom = min(side / max(pg.rect.width, pg.rect.height, 1), 12)
    pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=True)
    im = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
    box = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if box:
        im = im.crop((max(0, box[0] - margin), max(0, box[1] - margin), min(im.width, box[2] + margin), min(im.height, box[3] + margin)))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()
