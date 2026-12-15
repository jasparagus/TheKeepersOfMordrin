"""
Reflow-friendly EPUB 3 (with EPUB 2 NCX compatibility) Renderer for
The Keepers of Mordrin publishing pipeline.

Uses only the Python standard library (zipfile, xml, uuid, datetime) plus
Pillow (already in Helpers/requirements.txt) for optional high-quality JPEG
encoding of embedded illustrations.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import io
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union
import uuid
from xml.sax.saxutils import escape as _xml_escape
import zipfile

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None

from book_model import (
    BookDocument,
    Block,
    ChapterDocument,
    HeadingBlock,
    ImageBlock,
    ParagraphBlock,
    SceneBreakBlock,
    StanzaBlock,
    TextRun,
    get_default_output_filename,
)

# --- EPUB IMAGE CONFIGURATION ---
# Errs on the side of high visual quality:
# - Native resolution preserved up to 1800px on the longest edge
# - Quality 92 with 4:4:4 chroma subsampling (0) keeps illustration linework & colors sharp
# - Baseline JPEG (progressive=False) maximizes compatibility with e-ink / Kindle readers
EPUB_JPEG_QUALITY = 92
EPUB_JPEG_SUBSAMPLING = 0
EPUB_MAX_IMAGE_DIM = 1800
# --------------------------------


@dataclass
class _BundledImage:
    item_id: str
    href: str  # Relative to OEBPS/, e.g. 'images/img_001.jpg'
    media_type: str
    data: bytes
    width: int
    height: int


@dataclass
class _EpubSection:
    item_id: str
    href: str  # Relative to OEBPS/, e.g. 'ch01.xhtml'
    title: str
    blocks: List[Block]


def _escape_text(text: str) -> str:
    """Escape text for XML/XHTML element content while preserving UTF-8 characters."""
    return _xml_escape(text)


def _escape_attr(text: str) -> str:
    """Escape text for XML/XHTML attribute values."""
    return _xml_escape(text, {'"': "&quot;", "'": "&#39;"})


def _has_transparency(img: "Image.Image") -> bool:
    """Return True only if an image genuinely contains semi-transparent or transparent pixels."""
    if img.mode in ("RGBA", "LA"):
        alpha = img.getchannel("A")
        lo, _ = alpha.getextrema()
        return lo < 255
    if img.mode == "P" and "transparency" in img.info:
        rgba = img.convert("RGBA")
        lo, _ = rgba.getchannel("A").getextrema()
        return lo < 255
    return False


def _encode_image_for_epub(
    img_path: Path,
    lossless: bool = False,
    jpeg_quality: int = EPUB_JPEG_QUALITY,
    max_dim: int = EPUB_MAX_IMAGE_DIM,
) -> Tuple[bytes, str, str, int, int]:
    """
    Prepare an image for embedding in an EPUB archive.

    Returns (raw_bytes, file_extension, mime_type, width, height).
    Opaque PNG/JPG images are encoded as high-quality baseline JPEGs by default
    (unless lossless=True or the image has transparency).
    """
    if Image is None:
        raw = img_path.read_bytes()
        ext = img_path.suffix.lower().lstrip(".") or "png"
        if ext == "jpeg":
            ext = "jpg"
        mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
        return raw, ext, mime, 0, 0

    with Image.open(img_path) as raw_img:
        img = ImageOps.exif_transpose(raw_img) if ImageOps is not None else raw_img
        width, height = img.size

        # Gently downscale only if an image exceeds max_dim on its longest edge
        if not lossless and max_dim > 0 and max(width, height) > max_dim:
            resample = getattr(Image, "Resampling", Image).LANCZOS
            img = img.copy()
            img.thumbnail((max_dim, max_dim), resample)
            width, height = img.size

        if lossless:
            raw = img_path.read_bytes()
            ext = img_path.suffix.lower().lstrip(".") or "png"
            if ext == "jpeg":
                ext = "jpg"
            mime = "image/jpeg" if ext == "jpg" else f"image/{ext}"
            return raw, ext, mime, width, height

        if _has_transparency(img):
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), "png", "image/png", width, height

        # Convert opaque artwork to high-quality baseline JPEG
        rgb_img = img.convert("RGB") if img.mode != "RGB" else img
        buf = io.BytesIO()
        rgb_img.save(
            buf,
            format="JPEG",
            quality=jpeg_quality,
            subsampling=EPUB_JPEG_SUBSAMPLING,
            optimize=True,
            progressive=False,
        )
        return buf.getvalue(), "jpg", "image/jpeg", width, height


def _render_runs_xhtml(runs: List[TextRun]) -> str:
    """Convert TextRun spans into escaped XHTML inline markup."""
    parts: List[str] = []
    for run in runs:
        if not run.text:
            continue
        escaped = _escape_text(run.text)
        if run.bold and run.italic:
            parts.append(f"<strong><em>{escaped}</em></strong>")
        elif run.bold:
            parts.append(f"<strong>{escaped}</strong>")
        elif run.italic:
            parts.append(f"<em>{escaped}</em>")
        else:
            parts.append(escaped)
    return "".join(parts)


def _split_book_into_sections(book: BookDocument) -> List[_EpubSection]:
    """
    Build the ordered list of EPUB XHTML sections.

    - Standard multi-chapter books: one XHTML file per chapter markdown file.
    - Single-file books with '##' sections (e.g., Picturebook spreads): split on
      level-2 headings so each spread opens cleanly on its own screen and appears
      in the Table of Contents.
    """
    sections: List[_EpubSection] = []

    if len(book.chapters) == 1:
        ch = book.chapters[0]
        h2_indices = [
            i for i, b in enumerate(ch.blocks) if isinstance(b, HeadingBlock) and b.level == 2
        ]
        if len(h2_indices) >= 2:
            # Check for meaningful content before the first H2 (ignore standalone book title H1)
            preamble = [
                b
                for b in ch.blocks[: h2_indices[0]]
                if not (isinstance(b, HeadingBlock) and b.level == 1)
            ]
            if preamble:
                idx = len(sections) + 1
                sections.append(
                    _EpubSection(
                        item_id=f"ch{idx:02d}",
                        href=f"ch{idx:02d}.xhtml",
                        title=ch.title,
                        blocks=ch.blocks[: h2_indices[0]],
                    )
                )

            for pos, start in enumerate(h2_indices):
                end = h2_indices[pos + 1] if pos + 1 < len(h2_indices) else len(ch.blocks)
                heading_block = ch.blocks[start]
                assert isinstance(heading_block, HeadingBlock)
                # Promote spread heading to H1 inside its dedicated section file
                section_blocks: List[Block] = [HeadingBlock(level=1, text=heading_block.text)]
                section_blocks.extend(ch.blocks[start + 1 : end])
                idx = len(sections) + 1
                sections.append(
                    _EpubSection(
                        item_id=f"ch{idx:02d}",
                        href=f"ch{idx:02d}.xhtml",
                        title=heading_block.text,
                        blocks=section_blocks,
                    )
                )
            return sections

    for idx, ch in enumerate(book.chapters, start=1):
        sections.append(
            _EpubSection(
                item_id=f"ch{idx:02d}",
                href=f"ch{idx:02d}.xhtml",
                title=ch.title,
                blocks=ch.blocks,
            )
        )
    return sections


def _build_stylesheet(adaptation_type: str) -> str:
    """
    Generate reflow-friendly CSS that respects user font, font-size, margin,
    and light/sepia/dark-mode settings on phones, Kindles, and e-readers.
    """
    if adaptation_type == "novel":
        paragraph_css = """\
p {
  margin: 0;
  text-indent: 1.4em;
}

p.first {
  text-indent: 0;
}
"""
    else:
        # Chapterbooks & Picturebooks read best on phones/e-readers with clear paragraph gaps
        paragraph_css = """\
p {
  margin: 0 0 0.85em 0;
  text-indent: 0;
}
"""

    return f"""\
/* Reflow-friendly stylesheet for The Keepers of Mordrin ebooks.
   Intentionally avoids fixed body font-family, font-size, and colors
   so phones, Kindles, and e-readers honor user reading preferences
   (font selection, size scaling, dark mode, and sepia themes). */

body {{
  margin: 0;
  padding: 0;
  line-height: 1.5;
}}

/* Cover Page */
html.cover-html,
body.cover-body {{
  margin: 0;
  padding: 0;
  height: 100%;
  width: 100%;
}}

div.cover-wrap {{
  text-align: center;
  margin: 0;
  padding: 0;
  height: 100%;
  width: 100%;
}}

/* Title Page */
section.title-page {{
  text-align: center;
  margin-top: 22%;
  padding: 0 1em;
}}

p.series-label {{
  font-size: 0.95em;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  margin: 0 0 0.8em 0;
  text-indent: 0;
  opacity: 0.75;
}}

h1.book-title {{
  font-size: 2em;
  line-height: 1.2;
  margin: 0.2em 0 0.6em 0;
  text-align: center;
}}

hr.title-rule {{
  width: 28%;
  margin: 1.2em auto;
  border: none;
  border-top: 1px solid currentColor;
  opacity: 0.45;
}}

p.book-author {{
  font-size: 1.05em;
  font-style: italic;
  margin: 0.8em 0 0 0;
  text-indent: 0;
}}

/* Table of Contents */
nav#toc h1 {{
  font-size: 1.5em;
  text-align: center;
  margin: 1.2em 0 1.2em 0;
}}

nav#toc ol {{
  list-style-type: none;
  padding-left: 0;
  margin: 0 auto;
  max-width: 30em;
}}

nav#toc li {{
  margin: 0.55em 0;
  line-height: 1.35;
}}

nav#toc a {{
  text-decoration: none;
  color: inherit;
}}

/* Chapter Headings */
h1 {{
  font-size: 1.55em;
  line-height: 1.25;
  text-align: center;
  margin: 1.4em 0 1.1em 0;
  break-after: avoid;
  page-break-after: avoid;
}}

h2 {{
  font-size: 1.25em;
  line-height: 1.3;
  margin: 1.3em 0 0.7em 0;
  break-after: avoid;
  page-break-after: avoid;
}}

h3 {{
  font-size: 1.1em;
  line-height: 1.3;
  margin: 1.1em 0 0.6em 0;
  break-after: avoid;
  page-break-after: avoid;
}}

/* Body Paragraphs */
{paragraph_css}
/* Verse Stanzas (Picturebooks & Poetry) */
p.stanza {{
  margin: 0 0 1.15em 0;
  text-indent: 0;
  line-height: 1.55;
  break-inside: avoid;
  page-break-inside: avoid;
}}

/* Scene Dividers (adapts to light, sepia, and dark themes via currentColor) */
hr.scene-break {{
  width: 32%;
  margin: 1.5em auto;
  border: none;
  border-top: 1px solid currentColor;
  opacity: 0.45;
}}

/* Inline Illustrations */
figure.illustration {{
  margin: 1.25em auto;
  padding: 0;
  text-align: center;
  break-inside: avoid;
  page-break-inside: avoid;
}}

figure.illustration img {{
  max-width: 100%;
  height: auto;
  max-height: 85vh;
  display: inline-block;
}}
"""


def _build_container_xml() -> str:
    return """\
<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def _build_cover_xhtml(book_title: str, cover_img: _BundledImage) -> str:
    title_esc = _escape_text(book_title)
    href_esc = _escape_attr(cover_img.href)
    if cover_img.width > 0 and cover_img.height > 0:
        w, h = cover_img.width, cover_img.height
        body_inner = f"""\
  <div class="cover-wrap">
    <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1" width="100%" height="100%" viewBox="0 0 {w} {h}" preserveAspectRatio="xMidYMid meet">
      <image width="{w}" height="{h}" xlink:href="{href_esc}"/>
    </svg>
  </div>"""
    else:
        body_inner = f"""\
  <div class="cover-wrap">
    <img src="{href_esc}" alt="{_escape_attr(book_title)} Cover" style="max-width: 100%; max-height: 100%; height: auto;"/>
  </div>"""

    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" class="cover-html" xml:lang="en" lang="en">
<head>
  <meta charset="UTF-8"/>
  <title>{title_esc}</title>
  <link rel="stylesheet" type="text/css" href="styles/book.css"/>
</head>
<body class="cover-body" epub:type="cover">
{body_inner}
</body>
</html>
"""


def _build_title_xhtml(book: BookDocument) -> str:
    title_esc = _escape_text(book.title)
    title_norm = book.title.strip().lower()
    series_norm = (book.series or "").strip().lower()
    author_norm = (book.author or "").strip().lower()

    show_series = bool(series_norm) and series_norm != title_norm
    show_author = bool(author_norm) and author_norm != title_norm and (not show_series or author_norm != series_norm)

    lines = []
    if show_series:
        lines.append(f'    <p class="series-label">{_escape_text(book.series)}</p>')
    lines.append(f'    <h1 class="book-title">{title_esc}</h1>')
    if show_author:
        lines.append('    <hr class="title-rule"/>')
        lines.append(f'    <p class="book-author">{_escape_text(book.author)}</p>')
    else:
        lines.append('    <hr class="title-rule"/>')
    inner_html = "\n".join(lines)

    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">
<head>
  <meta charset="UTF-8"/>
  <title>{title_esc}</title>
  <link rel="stylesheet" type="text/css" href="styles/book.css"/>
</head>
<body epub:type="frontmatter">
  <section class="title-page" epub:type="titlepage">
{inner_html}
  </section>
</body>
</html>
"""


def _build_nav_xhtml(
    book: BookDocument,
    sections: List[_EpubSection],
    has_cover: bool,
) -> str:
    toc_items = "\n".join(
        f'        <li><a href="{_escape_attr(sec.href)}">{_escape_text(sec.title)}</a></li>'
        for sec in sections
    )

    landmarks: List[str] = []
    if has_cover:
        landmarks.append('        <li><a epub:type="cover" href="cover.xhtml">Cover</a></li>')
    landmarks.append('        <li><a epub:type="titlepage" href="title.xhtml">Title Page</a></li>')
    landmarks.append('        <li><a epub:type="toc" href="nav.xhtml">Table of Contents</a></li>')
    if sections:
        landmarks.append(
            f'        <li><a epub:type="bodymatter" href="{_escape_attr(sections[0].href)}">Start Reading</a></li>'
        )
    landmarks_html = "\n".join(landmarks)

    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">
<head>
  <meta charset="UTF-8"/>
  <title>Table of Contents</title>
  <link rel="stylesheet" type="text/css" href="styles/book.css"/>
</head>
<body epub:type="frontmatter">
  <nav epub:type="toc" id="toc" role="doc-toc">
    <h1>Table of Contents</h1>
    <ol>
{toc_items}
    </ol>
  </nav>
  <nav epub:type="landmarks" id="landmarks" hidden="hidden">
    <h2>Landmarks</h2>
    <ol>
{landmarks_html}
    </ol>
  </nav>
</body>
</html>
"""


def _build_toc_ncx(
    book: BookDocument,
    book_uid: str,
    sections: List[_EpubSection],
) -> str:
    nav_points: List[str] = []
    for order, sec in enumerate(sections, start=1):
        nav_points.append(
            f"""\
    <navPoint id="navPoint-{order}" playOrder="{order}">
      <navLabel><text>{_escape_text(sec.title)}</text></navLabel>
      <content src="{_escape_attr(sec.href)}"/>
    </navPoint>"""
        )
    nav_points_xml = "\n".join(nav_points)

    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{_escape_attr(book_uid)}"/>
    <meta name="dtb:depth" content="1"/>
    <meta name="dtb:totalPageCount" content="0"/>
    <meta name="dtb:maxPageNumber" content="0"/>
  </head>
  <docTitle>
    <text>{_escape_text(book.title)}</text>
  </docTitle>
  <docAuthor>
    <text>{_escape_text(book.author)}</text>
  </docAuthor>
  <navMap>
{nav_points_xml}
  </navMap>
</ncx>
"""


def _build_section_xhtml(
    section: _EpubSection,
    image_map: Dict[Path, _BundledImage],
) -> str:
    body_lines: List[str] = []
    next_para_is_first = True

    for block in section.blocks:
        if isinstance(block, HeadingBlock):
            lvl = min(max(block.level, 1), 6)
            body_lines.append(f"    <h{lvl}>{_escape_text(block.text)}</h{lvl}>")
            next_para_is_first = True

        elif isinstance(block, SceneBreakBlock):
            body_lines.append('    <hr class="scene-break"/>')
            next_para_is_first = True

        elif isinstance(block, ImageBlock):
            resolved = block.path.resolve()
            bundled = image_map.get(resolved)
            if bundled is not None:
                alt = block.alt_text or "Illustration"
                body_lines.append(
                    f'    <figure class="illustration">\n'
                    f'      <img src="{_escape_attr(bundled.href)}" alt="{_escape_attr(alt)}"/>\n'
                    f'    </figure>'
                )
            next_para_is_first = True

        elif isinstance(block, ParagraphBlock):
            inner = _render_runs_xhtml(block.runs)
            cls = ' class="first"' if next_para_is_first else ""
            body_lines.append(f"    <p{cls}>{inner}</p>")
            next_para_is_first = False

        elif isinstance(block, StanzaBlock):
            rendered_lines = [_render_runs_xhtml(line_runs) for line_runs in block.lines]
            inner = "<br/>\n      ".join(rendered_lines)
            body_lines.append(f'    <p class="stanza">{inner}</p>')
            next_para_is_first = False

    body_html = "\n".join(body_lines)
    title_esc = _escape_text(section.title)

    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">
<head>
  <meta charset="UTF-8"/>
  <title>{title_esc}</title>
  <link rel="stylesheet" type="text/css" href="styles/book.css"/>
</head>
<body epub:type="bodymatter">
  <section epub:type="chapter">
{body_html}
  </section>
</body>
</html>
"""


def _build_content_opf(
    book: BookDocument,
    book_uid: str,
    sections: List[_EpubSection],
    cover_img: Optional[_BundledImage],
    inline_images: List[_BundledImage],
) -> str:
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    meta_lines = [
        f'    <dc:identifier id="bookid">{_escape_text(book_uid)}</dc:identifier>',
        f'    <dc:title>{_escape_text(book.title)}</dc:title>',
        f'    <dc:creator id="creator">{_escape_text(book.author)}</dc:creator>',
        '    <meta refines="#creator" property="role" scheme="marc:relators">aut</meta>',
        '    <dc:language>en</dc:language>',
        f'    <meta property="dcterms:modified">{modified}</meta>',
    ]

    if book.series:
        meta_lines.append(
            f'    <meta property="belongs-to-collection" id="series">{_escape_text(book.series)}</meta>'
        )
        meta_lines.append('    <meta refines="#series" property="collection-type">series</meta>')
        if book.book_number is not None:
            meta_lines.append(
                f'    <meta refines="#series" property="group-position">{book.book_number}</meta>'
            )

    if cover_img is not None:
        # EPUB 2 / Kindle compatibility cover meta
        meta_lines.append(f'    <meta name="cover" content="{_escape_attr(cover_img.item_id)}"/>')

    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="css" href="styles/book.css" media-type="text/css"/>',
    ]

    if cover_img is not None:
        manifest_lines.append(
            f'    <item id="{_escape_attr(cover_img.item_id)}" href="{_escape_attr(cover_img.href)}" '
            f'media-type="{_escape_attr(cover_img.media_type)}" properties="cover-image"/>'
        )
        svg_prop = ' properties="svg"' if (cover_img.width > 0 and cover_img.height > 0) else ""
        manifest_lines.append(
            f'    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"{svg_prop}/>'
        )

    manifest_lines.append(
        '    <item id="titlepage" href="title.xhtml" media-type="application/xhtml+xml"/>'
    )

    for sec in sections:
        manifest_lines.append(
            f'    <item id="{_escape_attr(sec.item_id)}" href="{_escape_attr(sec.href)}" '
            f'media-type="application/xhtml+xml"/>'
        )

    for img in inline_images:
        manifest_lines.append(
            f'    <item id="{_escape_attr(img.item_id)}" href="{_escape_attr(img.href)}" '
            f'media-type="{_escape_attr(img.media_type)}"/>'
        )

    spine_lines: List[str] = []
    if cover_img is not None:
        spine_lines.append('    <itemref idref="cover"/>')
    spine_lines.append('    <itemref idref="titlepage"/>')
    spine_lines.append('    <itemref idref="nav"/>')
    for sec in sections:
        spine_lines.append(f'    <itemref idref="{_escape_attr(sec.item_id)}"/>')

    guide_lines: List[str] = []
    if cover_img is not None:
        guide_lines.append('    <reference type="cover" title="Cover" href="cover.xhtml"/>')
    guide_lines.append('    <reference type="toc" title="Table of Contents" href="nav.xhtml"/>')
    if sections:
        guide_lines.append(
            f'    <reference type="text" title="Start Reading" href="{_escape_attr(sections[0].href)}"/>'
        )

    meta_xml = "\n".join(meta_lines)
    manifest_xml = "\n".join(manifest_lines)
    spine_xml = "\n".join(spine_lines)
    guide_xml = "\n".join(guide_lines)

    return f"""\
<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="en">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
{meta_xml}
  </metadata>
  <manifest>
{manifest_xml}
  </manifest>
  <spine toc="ncx">
{spine_xml}
  </spine>
  <guide>
{guide_xml}
  </guide>
</package>
"""


def render_epub(
    book: BookDocument,
    output_path: Optional[Union[str, Path]] = None,
    lossless_images: bool = False,
    jpeg_quality: int = EPUB_JPEG_QUALITY,
) -> Path:
    """Render a BookDocument to a reflowable EPUB 3 (+ NCX) file and return the written path."""
    if output_path is None:
        final_path = book.folder / get_default_output_filename(book.prefix, book.title, "epub")
    else:
        candidate = Path(output_path)
        final_path = candidate if candidate.is_absolute() else (book.folder / candidate)

    # Stable deterministic UUID per book so e-readers recognize re-exports as updates
    book_uid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_DNS, f'keepersofmordrin.{book.adaptation_type}.{book.prefix}')}"

    sections = _split_book_into_sections(book)

    # Encode cover image (if present)
    cover_img: Optional[_BundledImage] = None
    if book.cover_path and book.cover_path.exists():
        print(f"  [EPUB] Cover image: {book.cover_path.name}")
        try:
            data, ext, mime, w, h = _encode_image_for_epub(
                book.cover_path, lossless=lossless_images, jpeg_quality=jpeg_quality
            )
            cover_img = _BundledImage(
                item_id="cover-image",
                href=f"images/cover.{ext}",
                media_type=mime,
                data=data,
                width=w,
                height=h,
            )
        except Exception as e:
            print(f"  [EPUB] Warning: Could not process cover image: {e}")

    # Collect and encode all unique inline illustrations
    image_map: Dict[Path, _BundledImage] = {}
    inline_images: List[_BundledImage] = []
    for sec in sections:
        for block in sec.blocks:
            if not isinstance(block, ImageBlock):
                continue
            if not block.path.exists():
                print(f"  [EPUB] Warning: Image not found at {block.path.name}")
                continue
            resolved = block.path.resolve()
            if resolved in image_map:
                continue
            try:
                data, ext, mime, w, h = _encode_image_for_epub(
                    block.path, lossless=lossless_images, jpeg_quality=jpeg_quality
                )
                img_idx = len(inline_images) + 1
                bundled = _BundledImage(
                    item_id=f"img-{img_idx:03d}",
                    href=f"images/img_{img_idx:03d}.{ext}",
                    media_type=mime,
                    data=data,
                    width=w,
                    height=h,
                )
                image_map[resolved] = bundled
                inline_images.append(bundled)
            except Exception as e:
                print(f"  [EPUB] Warning: Could not process image {block.path.name}: {e}")

    # Build EPUB documents
    container_xml = _build_container_xml()
    stylesheet_css = _build_stylesheet(book.adaptation_type)
    title_xhtml = _build_title_xhtml(book)
    nav_xhtml = _build_nav_xhtml(book, sections, has_cover=(cover_img is not None))
    toc_ncx = _build_toc_ncx(book, book_uid, sections)
    content_opf = _build_content_opf(book, book_uid, sections, cover_img, inline_images)

    final_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"  [EPUB] Packaging {len(sections)} section(s) and {len(inline_images)} illustration(s)...")

    with zipfile.ZipFile(final_path, "w") as zf:
        # 1. mimetype MUST be the first entry and MUST be stored uncompressed (ZIP_STORED)
        mimetype_info = zipfile.ZipInfo("mimetype")
        mimetype_info.compress_type = zipfile.ZIP_STORED
        zf.writestr(mimetype_info, b"application/epub+zip")

        # 2. Container & package metadata
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", toc_ncx.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/styles/book.css", stylesheet_css.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

        # 3. Cover & Title Page
        if cover_img is not None:
            cover_xhtml = _build_cover_xhtml(book.title, cover_img)
            zf.writestr("OEBPS/cover.xhtml", cover_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
            # Store JPEGs/PNGs with ZIP_STORED since they are already compressed binary media
            zf.writestr(f"OEBPS/{cover_img.href}", cover_img.data, compress_type=zipfile.ZIP_STORED)

        zf.writestr("OEBPS/title.xhtml", title_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

        # 4. Chapter / Spread XHTML files
        for sec in sections:
            sec_xhtml = _build_section_xhtml(sec, image_map)
            zf.writestr(f"OEBPS/{sec.href}", sec_xhtml.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)

        # 5. Embedded illustrations
        for img in inline_images:
            zf.writestr(f"OEBPS/{img.href}", img.data, compress_type=zipfile.ZIP_STORED)

    size_mb = final_path.stat().st_size / (1024 * 1024)
    print(f"  [EPUB] Saving to: {final_path} ({size_mb:.2f} MB)")
    return final_path


def validate_epub(epub_path: Union[str, Path]) -> List[str]:
    """
    Run structural and XML validation checks on an EPUB 3 archive.

    Returns a list of error strings (empty list means all checks passed).
    """
    import xml.etree.ElementTree as ET

    errors: List[str] = []
    path = Path(epub_path)
    if not path.exists():
        return [f"File not found: {path}"]

    with zipfile.ZipFile(path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            return ["EPUB archive is empty."]

        # 1. Check mimetype entry order, compression, and exact payload
        first = infos[0]
        if first.filename != "mimetype":
            errors.append(f"First ZIP entry must be 'mimetype', found '{first.filename}'.")
        if first.compress_type != zipfile.ZIP_STORED:
            errors.append("'mimetype' entry must be stored uncompressed (ZIP_STORED).")
        if zf.read(first.filename) != b"application/epub+zip":
            errors.append("'mimetype' content must be exact bytes 'application/epub+zip'.")

        names = set(zf.namelist())
        if "META-INF/container.xml" not in names:
            errors.append("Missing META-INF/container.xml.")
            return errors

        # 2. Parse container.xml and locate OPF
        try:
            container_root = ET.fromstring(zf.read("META-INF/container.xml"))
        except ET.ParseError as e:
            errors.append(f"Invalid XML in META-INF/container.xml: {e}")
            return errors

        rootfile = container_root.find(
            ".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile"
        )
        if rootfile is None or not rootfile.attrib.get("full-path"):
            errors.append("container.xml missing <rootfile full-path=.../>.")
            return errors

        opf_path = rootfile.attrib["full-path"]
        if opf_path not in names:
            errors.append(f"OPF package file '{opf_path}' not found in archive.")
            return errors

        opf_dir = str(Path(opf_path).parent)
        opf_prefix = "" if opf_dir in ("", ".") else f"{opf_dir}/"

        # 3. Parse OPF, check manifest & spine integrity
        try:
            opf_root = ET.fromstring(zf.read(opf_path))
        except ET.ParseError as e:
            errors.append(f"Invalid XML in {opf_path}: {e}")
            return errors

        opf_ns = "{http://www.idpf.org/2007/opf}"
        manifest_ids = {}
        has_nav = False
        for item in opf_root.findall(f".//{opf_ns}manifest/{opf_ns}item"):
            item_id = item.attrib.get("id", "")
            href = item.attrib.get("href", "")
            props = item.attrib.get("properties", "").split()
            if "nav" in props:
                has_nav = True
            full_href = f"{opf_prefix}{href}"
            manifest_ids[item_id] = full_href
            if full_href not in names:
                errors.append(f"Manifest item '{item_id}' references missing file '{full_href}'.")

        if not has_nav:
            errors.append("OPF manifest is missing an EPUB 3 navigation document (properties='nav').")

        for itemref in opf_root.findall(f".//{opf_ns}spine/{opf_ns}itemref"):
            idref = itemref.attrib.get("idref", "")
            if idref not in manifest_ids:
                errors.append(f"Spine references unknown manifest id '{idref}'.")

        # 4. Validate well-formedness of every XML / XHTML / NCX entry
        for name in names:
            if name.endswith((".xhtml", ".xml", ".opf", ".ncx")):
                try:
                    ET.fromstring(zf.read(name))
                except ET.ParseError as e:
                    errors.append(f"Invalid XML in '{name}': {e}")

    return errors

