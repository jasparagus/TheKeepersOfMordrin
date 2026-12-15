"""
Print-friendly PDF Renderer for The Keepers of Mordrin publishing pipeline.

Consumes a parsed BookDocument from book_model.py and writes an A4 PDF
using fpdf2, preserving the project's print typography and layout.
"""

from pathlib import Path
from typing import List, Optional, Union
import sys

try:
    from fpdf import FPDF
except ImportError:
    print("Error: The 'fpdf2' library is not installed.")
    print("Please install requirements by running: pip install -r Helpers/requirements.txt")
    sys.exit(1)

try:
    from PIL import Image
except ImportError:
    Image = None  # Optional for aspect-ratio clamping

from book_model import (
    BookDocument,
    HeadingBlock,
    ImageBlock,
    ParagraphBlock,
    SceneBreakBlock,
    StanzaBlock,
    TextRun,
    get_default_output_filename,
)

# --- PDF CONFIGURATION ---
FONT_MAIN = "Times"
FONT_HEADER = "Helvetica"
FONT_TOC_BODY = "Times"

SIZE_TITLE = 36
SIZE_TOC_TITLE = 24
SIZE_TOC_BODY = 16
SIZE_H1 = 24
SIZE_H2 = 20
SIZE_H3 = 18
SIZE_MAIN = 18

# Intra-paragraph line height (16-18pt font is ~6mm; 9mm provides ~1.5x line spacing)
INTRA_PADDING = 9
# -------------------------


def sanitize_text(text: str) -> str:
    """Replace common unicode characters not supported by standard FPDF core fonts."""
    if not isinstance(text, str):
        return text
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2014", "-").replace("\u2013", "-")
    text = text.replace("\u2026", "...")
    return text.encode("latin-1", "replace").decode("latin-1")


def render_toc(pdf: FPDF, outline) -> None:
    """Callback used by fpdf2 to render the Table of Contents page."""
    pdf.set_y(30)
    pdf.set_x(pdf.l_margin)
    pdf.set_font(FONT_HEADER, "B", SIZE_TOC_TITLE)
    epw = getattr(pdf, "epw", 170)
    try:
        pdf.cell(w=epw, h=15, txt="Table of Contents", align="C", new_x="LMARGIN", new_y="NEXT")
    except TypeError:
        pdf.cell(epw, 15, "Table of Contents", align="C", ln=1)

    pdf.ln(10)
    pdf.set_font(FONT_TOC_BODY, "", SIZE_TOC_BODY)

    for section in outline:
        title = sanitize_text(section.name)
        page = str(section.page_number)

        title_w = pdf.get_string_width(title)
        page_w = pdf.get_string_width(page)
        dot_w = pdf.get_string_width(".")

        avail_w = epw - title_w - page_w - 10
        num_dots = int(avail_w / dot_w) if dot_w > 0 else 1
        if num_dots < 1:
            num_dots = 1

        line_text = f"{title} {'.' * num_dots} {page}"

        try:
            pdf.cell(0, 10, txt=line_text, align="L", new_x="LMARGIN", new_y="NEXT")
        except TypeError:
            pdf.cell(0, 10, line_text, align="L", ln=1)


class BookPDF(FPDF):
    def __init__(self, header_title: str = "The Keepers of Mordrin", *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.header_title = sanitize_text(header_title)

    def header(self) -> None:
        if self.page_no() > 2:
            self.set_font(FONT_HEADER, "I", 10)
            self.set_text_color(150, 150, 150)
            self.cell(0, 10, self.header_title, align="C")
            self.set_text_color(0, 0, 0)
            self.ln(15)

    def footer(self) -> None:
        if self.page_no() > 1:
            self.set_y(-15)
            self.set_font(FONT_HEADER, "I", 10)
            self.set_text_color(150, 150, 150)
            self.cell(0, 10, f"- {self.page_no()} -", align="C")
            self.set_text_color(0, 0, 0)


def _write_runs(pdf: FPDF, runs: List[TextRun]) -> None:
    """Write a sequence of styled TextRun spans to the current PDF cursor."""
    for run in runs:
        if not run.text:
            continue
        style = ("B" if run.bold else "") + ("I" if run.italic else "")
        pdf.set_font(FONT_MAIN, style, SIZE_MAIN)
        pdf.write(INTRA_PADDING, sanitize_text(run.text))


def _place_inline_image(pdf: FPDF, img_path: Path) -> None:
    """Embed an inline illustration centered on the page without overflowing margins."""
    epw = getattr(pdf, "epw", 170)
    eph = getattr(pdf, "eph", 257)
    target_h = eph * 0.3

    use_width = False
    if Image is not None:
        try:
            with Image.open(img_path) as im:
                w, h = im.size
                if h > 0 and (w / h) * target_h > epw:
                    use_width = True
        except Exception:
            pass

    if use_width:
        pdf.image(str(img_path), w=epw, x="C")
    else:
        pdf.image(str(img_path), h=target_h, x="C")


def render_pdf(book: BookDocument, output_path: Optional[Union[str, Path]] = None) -> Path:
    """Render a BookDocument to a print-ready PDF file and return the written path."""
    if output_path is None:
        final_path = book.folder / get_default_output_filename(book.prefix, book.title, "pdf")
    else:
        candidate = Path(output_path)
        final_path = candidate if candidate.is_absolute() else (book.folder / candidate)

    header_label = (
        book.series
        if book.title == book.series
        else f"{book.series}: {book.title}"
    )

    pdf = BookPDF(header_title=header_label, unit="mm", format="A4")
    pdf.set_margins(20, 20, 20)
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.set_title(sanitize_text(book.title))
    pdf.set_author(sanitize_text(book.author))

    # 0. Optional Cover Page
    if book.cover_path and book.cover_path.exists():
        print(f"  [PDF] Cover image: {book.cover_path.name}")
        pdf.add_page()
        try:
            pdf.image(str(book.cover_path), x=0, y=0, w=pdf.w, h=pdf.h)
        except Exception as e:
            print(f"  [PDF] Warning: Could not add cover image: {e}")

    # 1. Title Page
    pdf.add_page()
    pdf.set_font(FONT_HEADER, "B", SIZE_TITLE)
    pdf.ln(80)

    safe_title = sanitize_text(book.title)
    epw = getattr(pdf, "epw", 170)
    try:
        pdf.cell(w=epw, h=20, txt=safe_title, align="C", new_x="LMARGIN", new_y="NEXT")
    except TypeError:
        pdf.cell(0, 20, safe_title, align="C", ln=1)

    # 2. Table of Contents Placeholder
    if hasattr(pdf, "insert_toc_placeholder"):
        pdf.add_page()
        pdf.insert_toc_placeholder(render_toc, pages=1)
    else:
        print("  [PDF] Note: installed fpdf2 version does not support automatic TOC generation. Skipping TOC.")

    # 3. Chapters
    for chapter in book.chapters:
        print(f"  [PDF] Processing: {chapter.source_path.name}")
        pdf.add_page()

        for idx, block in enumerate(chapter.blocks):
            is_last = idx == len(chapter.blocks) - 1

            if isinstance(block, HeadingBlock):
                header_text = sanitize_text(block.text)
                if block.level == 1:
                    pdf.set_font(FONT_HEADER, "B", SIZE_H1)
                    if hasattr(pdf, "start_section"):
                        pdf.start_section(header_text)
                    try:
                        pdf.cell(0, 15, txt=header_text, align="C", new_x="LMARGIN", new_y="NEXT")
                    except TypeError:
                        pdf.cell(0, 15, header_text, align="C", ln=1)
                    pdf.ln(8 + (INTRA_PADDING if not is_last else 0))
                elif block.level == 2:
                    pdf.set_font(FONT_HEADER, "B", SIZE_H2)
                    try:
                        pdf.cell(0, 12, txt=header_text, new_x="LMARGIN", new_y="NEXT")
                    except TypeError:
                        pdf.cell(0, 12, header_text, align="L", ln=1)
                    pdf.ln(4 + (INTRA_PADDING if not is_last else 0))
                else:
                    pdf.set_font(FONT_HEADER, "B", SIZE_H3)
                    try:
                        pdf.cell(0, 10, txt=header_text, new_x="LMARGIN", new_y="NEXT")
                    except TypeError:
                        pdf.cell(0, 10, header_text, align="L", ln=1)
                    pdf.ln(4 + (INTRA_PADDING if not is_last else 0))

            elif isinstance(block, SceneBreakBlock):
                pdf.ln(8)
                y = pdf.get_y()
                center = pdf.w / 2
                pdf.set_draw_color(150, 150, 150)
                pdf.set_line_width(0.5)
                pdf.line(center - 20, y, center + 20, y)
                pdf.set_draw_color(0, 0, 0)
                pdf.set_line_width(0.2)
                pdf.ln(12 + (INTRA_PADDING if not is_last else 0))

            elif isinstance(block, ImageBlock):
                if block.path.exists():
                    pdf.ln(5)
                    try:
                        _place_inline_image(pdf, block.path)
                    except Exception as e:
                        print(f"  [PDF] Warning: Could not add image {block.path.name}: {e}")
                    pdf.ln(5 + (INTRA_PADDING if not is_last else 0))
                else:
                    print(f"  [PDF] Warning: Image not found at {block.path.name}")

            elif isinstance(block, ParagraphBlock):
                pdf.set_font(FONT_MAIN, "", SIZE_MAIN)
                _write_runs(pdf, block.runs)
                pdf.ln(INTRA_PADDING * (2 if not is_last else 1))

            elif isinstance(block, StanzaBlock):
                pdf.set_font(FONT_MAIN, "", SIZE_MAIN)
                for line_runs in block.lines:
                    _write_runs(pdf, line_runs)
                    pdf.ln(INTRA_PADDING)
                if not is_last:
                    pdf.ln(INTRA_PADDING)

    final_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"  [PDF] Saving to: {final_path}")
    pdf.output(str(final_path))
    return final_path
