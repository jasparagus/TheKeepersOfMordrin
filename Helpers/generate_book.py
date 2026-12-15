"""
Book Generation Script (PDF & EPUB) for The Keepers of Mordrin Adaptations

Interactive Usage (Default — launched by _generate_book.sh or _generate_book.bat):
    python Helpers/generate_book.py

Direct CLI Usage (Optional):
    python Helpers/generate_book.py [prefix] [--folder FOLDER_PATH] [--format both|pdf|epub]
                                    [--output OUTPUT_FILE] [--title "Book Title"]
                                    [--author "Author Name"] [--lossless-images]
"""

import argparse
from pathlib import Path
import sys
from typing import Optional, Sequence, Tuple, Union

# Ensure sibling helper modules are importable regardless of current working directory
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from book_model import (
    DEFAULT_AUTHOR,
    PROJECT_ROOT,
    discover_book_folders,
    discover_books_in_folder,
    get_default_output_filename,
    inspect_chapter,
    load_book,
)
from epub_renderer import render_epub, validate_epub
from pdf_renderer import render_pdf


def _resolve_output_paths(
    output_arg: Optional[str],
    formats: Sequence[str],
) -> Tuple[Optional[Path], Optional[Path]]:
    """Resolve optional --output override into (pdf_output, epub_output)."""
    if not output_arg:
        return None, None

    out = Path(output_arg)
    if len(formats) == 1:
        return (out, None) if formats[0] == "pdf" else (None, out)

    # When generating both formats with --output, derive sibling .pdf and .epub paths
    return out.with_suffix(".pdf"), out.with_suffix(".epub")


def generate_book(
    prefix: str,
    folder_path: Union[str, Path] = "2. Chapterbook",
    formats: Sequence[str] = ("pdf", "epub"),
    output: Optional[str] = None,
    book_title: Optional[str] = None,
    author: str = DEFAULT_AUTHOR,
    lossless_images: bool = False,
) -> bool:
    """Parse a book once and render PDF and/or EPUB outputs in parallel."""
    book = load_book(
        prefix=prefix,
        folder_path=folder_path,
        book_title=book_title,
        author=author,
    )
    if book is None:
        return False

    norm_formats = tuple(dict.fromkeys(f.lower() for f in formats))
    fmt_label = " + ".join(f.upper() for f in norm_formats)
    print(f"\nFound {len(book.chapters)} chapter(s) for '{book.prefix}' ({book.title}).")
    print(f"Generating: {fmt_label}")

    pdf_out_arg, epub_out_arg = _resolve_output_paths(output, norm_formats)
    produced: list[Path] = []

    if "pdf" in norm_formats:
        pdf_path = render_pdf(book, output_path=pdf_out_arg)
        produced.append(pdf_path)

    if "epub" in norm_formats:
        epub_path = render_epub(
            book,
            output_path=epub_out_arg,
            lossless_images=lossless_images,
        )
        errors = validate_epub(epub_path)
        if errors:
            print("  [EPUB] Warning — validation reported issues:")
            for err in errors:
                print(f"    - {err}")
        produced.append(epub_path)

    print("\nDone! Generated:")
    for out_path in produced:
        size_mb = out_path.stat().st_size / (1024 * 1024)
        print(f"  - {out_path.name} ({size_mb:.2f} MB)")
    return True


# --- INTERACTIVE CLI WORKFLOW ---


def print_preview(folder: Path, book_info: dict, author: str = DEFAULT_AUTHOR) -> None:
    """Display a detailed preview of the selected book before generating."""
    prefix = book_info["prefix"]
    title = book_info["title"]
    chapters = book_info["chapters"]
    covers = book_info["covers"]

    pdf_name = get_default_output_filename(prefix, title, "pdf")
    epub_name = get_default_output_filename(prefix, title, "epub")
    pdf_path = folder / pdf_name
    epub_path = folder / epub_name

    print("\n" + "=" * 68)
    print(f'  BOOK PREVIEW: {prefix} — "{title}"')
    print("=" * 68)
    print(f"  Folder      : {folder.name}")
    print(f"  Author      : {author}")
    print(
        f"  PDF Output  : {pdf_name}"
        + (" (will overwrite existing)" if pdf_path.exists() else " (new file)")
    )
    print(
        f"  EPUB Output : {epub_name}"
        + (" (will overwrite existing)" if epub_path.exists() else " (new file)")
    )
    if covers:
        print(f"  Cover Image : {covers[0].name}")
    else:
        print("  Cover Image : None (will start with Title Page)")

    print(f"  Chapters    : {len(chapters)} file(s)")
    print("-" * 68)

    total_words = 0
    total_imgs_ok = 0
    total_imgs_missing = 0

    for idx, ch_path in enumerate(chapters, start=1):
        info = inspect_chapter(ch_path)
        total_words += info["word_count"]
        imgs = info["images"]
        ok_count = sum(1 for _, exists in imgs if exists)
        missing = [name for name, exists in imgs if not exists]
        total_imgs_ok += ok_count
        total_imgs_missing += len(missing)

        img_summary = f"{ok_count}/{len(imgs)} images" if imgs else "no images"
        if missing:
            img_summary += f" [MISSING: {', '.join(missing)}]"

        print(f"  {idx:2d}. {ch_path.name}")
        print(f"      Heading: {info['heading']} (~{info['word_count']} words, {img_summary})")

    print("-" * 68)
    print(
        f"  Total: ~{total_words:,} words | {total_imgs_ok} image(s) ready"
        + (f" | {total_imgs_missing} MISSING" if total_imgs_missing else "")
    )
    print("=" * 68)


def interactive_wizard(author: str = DEFAULT_AUTHOR, lossless_images: bool = False) -> None:
    """Run the step-by-step interactive folder -> book -> preview -> generate workflow."""
    print("====================================================================")
    print("      The Keepers of Mordrin — Book Generator (PDF & EPUB)          ")
    print("====================================================================")

    while True:
        # Step 1: Select a folder
        folders = discover_book_folders(PROJECT_ROOT)
        if not folders:
            print(f"No book folders found in {PROJECT_ROOT}")
            return

        print("\nStep 1: Select a Book Folder:")
        for idx, folder in enumerate(folders, start=1):
            books = discover_books_in_folder(folder)
            ready_count = sum(1 for b in books if b["chapters"])
            print(f"  [{idx}] {folder.name} ({ready_count} book(s) with chapters, {len(books)} total)")
        print("  [Q] Quit")

        choice = input("\nEnter folder number (or Q to quit): ").strip()
        if choice.lower() in {"q", "quit", "exit", "c", "cancel"}:
            print("Cancelled.")
            return

        if not choice.isdigit() or not (1 <= int(choice) <= len(folders)):
            print("Invalid selection. Please enter a number from the list.")
            continue

        selected_folder = folders[int(choice) - 1]

        # Step 2: Select a book in the chosen folder
        while True:
            books = discover_books_in_folder(selected_folder)
            if not books:
                print(f"\nNo books found in '{selected_folder.name}'.")
                break

            print(f"\nStep 2: Select a Book in '{selected_folder.name}':")
            for idx, b in enumerate(books, start=1):
                ch_count = len(b["chapters"])
                cov_status = f"cover: {b['covers'][0].name}" if b["covers"] else "no cover"
                status = (
                    f"{ch_count} chapter(s), {cov_status}"
                    if ch_count > 0
                    else "outline only (no chapters yet)"
                )
                print(f'  [{idx}] {b["prefix"]} — "{b["title"]}" ({status})')
            print("  [B] Back to folder list")
            print("  [Q] Quit")

            b_choice = input("\nEnter book number (or B to go back, Q to quit): ").strip()
            if b_choice.lower() in {"q", "quit", "exit"}:
                print("Cancelled.")
                return
            if b_choice.lower() in {"b", "back"}:
                break

            if not b_choice.isdigit() or not (1 <= int(b_choice) <= len(books)):
                print("Invalid selection. Please enter a book number from the list.")
                continue

            selected_book = books[int(b_choice) - 1]
            if not selected_book["chapters"]:
                print(
                    f"\nNote: '{selected_book['prefix']}' ({selected_book['title']}) "
                    "only has an outline so far and has no chapter markdown files to generate."
                )
                continue

            # Step 3: Preview contents & choose output format
            while True:
                print_preview(selected_folder, selected_book, author=author)
                action = (
                    input(
                        "\nStep 3: Choose action — [G]enerate Both (PDF + EPUB) / "
                        "[P]DF only / [E]PUB only / [T]itle edit / [B]ack / [C]ancel [default: G]: "
                    )
                    .strip()
                    .lower()
                )

                selected_formats: Optional[Tuple[str, ...]] = None
                if action in {"", "g", "generate", "both", "y", "yes"}:
                    selected_formats = ("pdf", "epub")
                elif action in {"p", "pdf"}:
                    selected_formats = ("pdf",)
                elif action in {"e", "epub"}:
                    selected_formats = ("epub",)

                if selected_formats is not None:
                    generate_book(
                        prefix=selected_book["prefix"],
                        folder_path=selected_folder,
                        formats=selected_formats,
                        book_title=selected_book["title"],
                        author=author,
                        lossless_images=lossless_images,
                    )
                    again = input("\nGenerate another book? [y/N]: ").strip().lower()
                    if again in {"y", "yes"}:
                        break
                    return
                elif action in {"t", "title"}:
                    new_title = input(f"Enter new book title [{selected_book['title']}]: ").strip()
                    if new_title:
                        selected_book["title"] = new_title
                elif action in {"b", "back"}:
                    break
                elif action in {"c", "cancel", "q", "quit", "n", "no"}:
                    print("Cancelled.")
                    return
                else:
                    print(
                        "Please enter G (Both), P (PDF only), E (EPUB only), "
                        "T (Title edit), B (Back), or C (Cancel)."
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Generate Print PDF and Reflowable EPUB Books from Markdown Chapters"
    )
    parser.add_argument(
        "prefix",
        nargs="?",
        default=None,
        help="Optional prefix for the book's files (e.g., '01_TKoM'). Omit to run interactive wizard.",
    )
    parser.add_argument(
        "--folder",
        default="2. Chapterbook",
        help="Path to the folder containing chapter markdown files (used when prefix is given).",
    )
    parser.add_argument(
        "--format",
        choices=["both", "pdf", "epub"],
        default="both",
        help="Output format(s) to generate: both (default), pdf, or epub.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional custom output file path (defaults to {prefix}_00_{title}.{pdf,epub}).",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Book title (auto-detected from Outline if omitted).",
    )
    parser.add_argument(
        "--author",
        default=DEFAULT_AUTHOR,
        help=f"Book author metadata (default: '{DEFAULT_AUTHOR}').",
    )
    parser.add_argument(
        "--lossless-images",
        action="store_true",
        help="Keep original PNG images in EPUB instead of high-quality JPEG encoding.",
    )

    args = parser.parse_args()
    if args.prefix:
        fmt_tuple = ("pdf", "epub") if args.format == "both" else (args.format,)
        ok = generate_book(
            prefix=args.prefix,
            folder_path=args.folder,
            formats=fmt_tuple,
            output=args.output,
            book_title=args.title,
            author=args.author,
            lossless_images=args.lossless_images,
        )
        sys.exit(0 if ok else 1)
    else:
        try:
            interactive_wizard(author=args.author, lossless_images=args.lossless_images)
        except KeyboardInterrupt:
            print("\nCancelled.")
