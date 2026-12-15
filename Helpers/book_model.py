"""
Shared book discovery, metadata extraction, and Markdown parsing model
for The Keepers of Mordrin publishing pipeline (PDF & EPUB).
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
import urllib.parse
from typing import List, Optional, Union

# --- PATH & METADATA DEFAULTS ---
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent

DEFAULT_SERIES = "The Keepers of Mordrin"
DEFAULT_AUTHOR = "The Keepers of Mordrin"

SCENE_BREAK_TOKENS = {"---", "***", "- - -", "* * *"}

# Inline emphasis regex:
# - ***bold italic***
# - **bold**
# - *italic*
# - _italic_ (only when bounded outside word characters so filenames/identifiers stay intact)
INLINE_TOKEN_RE = re.compile(
    r"(\*\*\*[^*\n]+?\*\*\*|\*\*[^*\n]+?\*\*|\*[^*\n]+?\*|(?<!\w)_[^_\n]+?_(?!\w))"
)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
IMAGE_RE = re.compile(r"^!\[(.*?)\]\((.*?)\)$")


# --- DOCUMENT INTERMEDIATE REPRESENTATION (IR) ---


@dataclass
class TextRun:
    """A styled span of text within a paragraph or verse line."""

    text: str
    bold: bool = False
    italic: bool = False


@dataclass
class HeadingBlock:
    """A Markdown heading (#, ##, ###, ...)."""

    level: int
    text: str


@dataclass
class ParagraphBlock:
    """A standard prose paragraph."""

    runs: List[TextRun]


@dataclass
class StanzaBlock:
    """A verse stanza consisting of two or more consecutive non-blank lines."""

    lines: List[List[TextRun]]


@dataclass
class SceneBreakBlock:
    """A thematic scene divider (---, ***, etc.)."""


@dataclass
class ImageBlock:
    """An inline illustration block."""

    alt_text: str
    rel_path: str
    path: Path


Block = Union[HeadingBlock, ParagraphBlock, StanzaBlock, SceneBreakBlock, ImageBlock]


@dataclass
class ChapterDocument:
    """A parsed Markdown chapter file."""

    source_path: Path
    title: str
    blocks: List[Block] = field(default_factory=list)


@dataclass
class BookDocument:
    """A complete parsed book ready for PDF and/or EPUB rendering."""

    prefix: str
    title: str
    series: str
    author: str
    folder: Path
    adaptation_type: str
    cover_path: Optional[Path]
    chapters: List[ChapterDocument] = field(default_factory=list)
    book_number: Optional[int] = None


# --- INLINE & BLOCK MARKDOWN PARSING ---


def parse_inline_runs(text: str) -> List[TextRun]:
    """Parse inline bold/italic Markdown spans into TextRun objects (preserving UTF-8)."""
    if not text:
        return []

    runs: List[TextRun] = []
    parts = INLINE_TOKEN_RE.split(text)
    for part in parts:
        if not part:
            continue
        if part.startswith("***") and part.endswith("***") and len(part) > 6:
            runs.append(TextRun(part[3:-3], bold=True, italic=True))
        elif part.startswith("**") and part.endswith("**") and len(part) > 4:
            runs.append(TextRun(part[2:-2], bold=True, italic=False))
        elif (
            (part.startswith("*") and part.endswith("*"))
            or (part.startswith("_") and part.endswith("_"))
        ) and len(part) > 2:
            runs.append(TextRun(part[1:-1], bold=False, italic=True))
        else:
            runs.append(TextRun(part, bold=False, italic=False))
    return runs


def _flush_text_buffer(text_buffer: List[str], blocks: List[Block]) -> None:
    """Convert buffered consecutive non-blank text lines into a ParagraphBlock or StanzaBlock."""
    if not text_buffer:
        return
    if len(text_buffer) == 1:
        blocks.append(ParagraphBlock(runs=parse_inline_runs(text_buffer[0])))
    else:
        blocks.append(StanzaBlock(lines=[parse_inline_runs(line) for line in text_buffer]))
    text_buffer.clear()


def parse_chapter_file(md_path: Path) -> ChapterDocument:
    """Parse a chapter Markdown file into a structured ChapterDocument."""
    raw_lines = md_path.read_text(encoding="utf-8").splitlines()
    blocks: List[Block] = []
    text_buffer: List[str] = []
    chapter_title: Optional[str] = None

    for raw_line in raw_lines:
        stripped = raw_line.strip()

        if not stripped:
            _flush_text_buffer(text_buffer, blocks)
            continue

        # Scene separator
        if stripped in SCENE_BREAK_TOKENS:
            _flush_text_buffer(text_buffer, blocks)
            blocks.append(SceneBreakBlock())
            continue

        # Headings (#, ##, ...)
        heading_match = HEADING_RE.match(stripped)
        if heading_match:
            _flush_text_buffer(text_buffer, blocks)
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            if level == 1 and chapter_title is None:
                chapter_title = heading_text
            blocks.append(HeadingBlock(level=level, text=heading_text))
            continue

        # Inline Images
        img_match = IMAGE_RE.match(stripped)
        if img_match:
            _flush_text_buffer(text_buffer, blocks)
            alt_text = img_match.group(1).strip()
            img_rel_path = urllib.parse.unquote(img_match.group(2).strip())
            img_path = md_path.parent / img_rel_path
            blocks.append(ImageBlock(alt_text=alt_text, rel_path=img_rel_path, path=img_path))
            continue

        # Standard prose line (or line of a verse stanza)
        text_buffer.append(stripped)

    _flush_text_buffer(text_buffer, blocks)

    if chapter_title is None:
        # Derive a clean fallback title from the filename
        m = re.match(r"^\d+_[A-Za-z0-9]+_\d+\.\s*(.+)$", md_path.stem)
        chapter_title = m.group(1).strip() if m else md_path.stem

    return ChapterDocument(source_path=md_path, title=chapter_title, blocks=blocks)


# --- DISCOVERY & METADATA HELPERS ---


def resolve_folder_path(folder_arg: Union[str, Path]) -> Path:
    """Resolve a folder path relative to either current working directory or PROJECT_ROOT."""
    candidate = Path(folder_arg)
    if candidate.exists():
        return candidate.resolve()
    root_candidate = PROJECT_ROOT / folder_arg
    if root_candidate.exists():
        return root_candidate.resolve()
    return candidate


def detect_adaptation_type(folder: Path) -> str:
    """Infer the adaptation type ('picturebook', 'chapterbook', 'novel', or 'book') from folder name."""
    lower = folder.name.lower()
    if "picture" in lower:
        return "picturebook"
    if "chapter" in lower:
        return "chapterbook"
    if "novel" in lower:
        return "novel"
    return "book"


def discover_book_folders(root_dir: Path = PROJECT_ROOT) -> List[Path]:
    """Return sorted list of book directories in the project root."""
    excluded = {".git", ".venv", "venv", "__pycache__", "Helpers", "Images", "Reference Materials"}
    folders: List[Path] = []
    for entry in sorted(root_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name in excluded:
            continue
        # Include numbered adaptation folders (e.g. '1. Picturebook', '2. Chapterbook') or any folder with .md files
        if re.match(r"^\d+\.", entry.name) or any(entry.glob("*.md")):
            folders.append(entry)
    return folders


def get_chapter_files(folder: Path, prefix: str) -> List[Path]:
    """Return sorted list of chapter markdown files for a given book prefix (excluding outlines/00)."""
    md_files: List[Path] = []
    for f in folder.glob(f"{prefix}_*.md"):
        if "_00" in f.name or "Outline" in f.name or "Table of Contents" in f.name or "Review" in f.name:
            continue
        md_files.append(f)
    md_files.sort(key=lambda x: x.name)
    return md_files


def get_cover_files(folder: Path, prefix: str) -> List[Path]:
    """Return sorted list of cover image files for a given book prefix (canonical Cover first)."""
    return sorted(
        [
            f
            for f in folder.glob(f"{prefix}*")
            if "_00" in f.name and "Cover" in f.name and f.suffix.lower() in {".png", ".jpg", ".jpeg"}
        ],
        key=lambda x: (not x.stem.lower().endswith("cover"), len(x.stem), x.name),
    )


def detect_book_title(folder: Path, prefix: str) -> str:
    """Automatically infer the book's human-readable title from its Outline or chapter files."""
    outline_files = sorted(folder.glob(f"{prefix}_00*.md"), key=lambda x: x.name)
    for outline_path in outline_files:
        try:
            content = outline_path.read_text(encoding="utf-8")
            # Pattern 1: '# Book N: Title'
            m = re.search(r"^#\s*Book\s+\d+\s*:\s*(.+)$", content, flags=re.MULTILINE)
            if m:
                return m.group(1).strip()
            # Pattern 2: 'This document describes the book "Title"'
            m = re.search(r'describes the book\s+"([^"]+)"', content, flags=re.IGNORECASE)
            if m:
                return m.group(1).strip()
            # Pattern 3: First top-level '# Heading' if not generic '# Overview'
            m = re.search(r"^#\s+(.+)$", content, flags=re.MULTILINE)
            if m and m.group(1).strip().lower() not in {"overview", "outline"}:
                return m.group(1).strip()
        except Exception:
            pass

    # Pattern 4: Derive from first chapter filename if it's a single-file story
    chapters = get_chapter_files(folder, prefix)
    if len(chapters) == 1:
        m = re.match(rf"^{re.escape(prefix)}_\d+\.\s*(.+)\.md$", chapters[0].name)
        if m and not m.group(1).lower().startswith("chapter"):
            return m.group(1).strip()

    # Fallback: clean up prefix
    parts = prefix.split("_", 1)
    if len(parts) == 2:
        return re.sub(r"(?<!^)(?=[A-Z])", " ", parts[1]).strip()
    return prefix


def parse_book_number(prefix: str) -> Optional[int]:
    """Extract the leading numeric book index from a prefix like '01_TKoM'."""
    m = re.match(r"^(\d+)_", prefix)
    if m:
        return int(m.group(1))
    return None


def discover_books_in_folder(folder: Path) -> List[dict]:
    """Discover all distinct book prefixes in a folder and summarize their contents."""
    prefixes = set()
    for f in folder.glob("*.md"):
        m = re.match(r"^(\d+_[A-Za-z0-9]+)_", f.name)
        if m:
            prefixes.add(m.group(1))

    books = []
    for prefix in sorted(prefixes):
        title = detect_book_title(folder, prefix)
        chapters = get_chapter_files(folder, prefix)
        covers = get_cover_files(folder, prefix)
        outlines = sorted(folder.glob(f"{prefix}_00*.md"), key=lambda x: x.name)
        books.append(
            {
                "prefix": prefix,
                "title": title,
                "chapters": chapters,
                "covers": covers,
                "outlines": outlines,
            }
        )
    return books


def inspect_chapter(md_path: Path) -> dict:
    """Extract chapter heading, word count, and referenced image status for preview."""
    heading = md_path.stem
    word_count = 0
    images = []
    try:
        lines = md_path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("# ") and heading == md_path.stem:
                heading = stripped.lstrip("#").strip()
            img_match = IMAGE_RE.match(stripped)
            if img_match:
                img_rel = urllib.parse.unquote(img_match.group(2).strip())
                img_path = md_path.parent / img_rel
                images.append((img_rel, img_path.exists()))
            else:
                word_count += len(stripped.split())
    except Exception:
        pass
    return {"heading": heading, "word_count": word_count, "images": images}


def get_default_output_filename(prefix: str, book_title: str, extension: str = "pdf") -> str:
    """Build the standardized output filename '{prefix}_00_{safe_title}.{ext}'."""
    safe_out_title = re.sub(r'[\\/:*?"<>|]+', "", book_title).replace(" ", "_")
    ext = extension.lstrip(".")
    return f"{prefix}_00_{safe_out_title}.{ext}"


def load_book(
    prefix: str,
    folder_path: Union[str, Path] = "2. Chapterbook",
    book_title: Optional[str] = None,
    author: str = DEFAULT_AUTHOR,
    series: str = DEFAULT_SERIES,
) -> Optional[BookDocument]:
    """Discover and parse all chapters of a book into a BookDocument."""
    folder = resolve_folder_path(folder_path)
    if not folder.exists():
        print(f"Directory not found: {folder}")
        return None

    if not book_title:
        book_title = detect_book_title(folder, prefix)

    md_files = get_chapter_files(folder, prefix)
    if not md_files:
        print(f"No valid chapter files found for prefix '{prefix}' in '{folder.name}'.")
        return None

    cover_files = get_cover_files(folder, prefix)
    cover_path = cover_files[0] if cover_files else None

    chapters = [parse_chapter_file(md_file) for md_file in md_files]

    return BookDocument(
        prefix=prefix,
        title=book_title,
        series=series,
        author=author,
        folder=folder,
        adaptation_type=detect_adaptation_type(folder),
        cover_path=cover_path,
        chapters=chapters,
        book_number=parse_book_number(prefix),
    )
