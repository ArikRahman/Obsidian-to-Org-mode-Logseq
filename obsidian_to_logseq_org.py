#!/usr/bin/env python3
"""
Obsidian vault -> Logseq Org graph converter (block-style Org).

Goals:
- Convert Markdown notes into Logseq-friendly Org where each "block" is a line
  starting with '*' (or '**', '***', ... for nesting).
- Keep Obsidian page references like [[Page]] intact (Logseq treats them as page refs).
- Route daily notes into `journals/YYYY-MM-DD.org`, everything else into `pages/`.
- Preserve relative structure under pages/ (optional) to avoid filename collisions.
- Avoid touching your original vault by default (unless --in-place is explicitly requested).

Usage examples:
  # Convert an Obsidian vault into a new Logseq graph directory:
  python3 logseq/obsidian_to_logseq_org.py \
    --vault /path/to/obsidian \
    --graph /path/to/logseq-graph \
    --preserve-folders

  # Convert a vault that is already inside your graph folder:
  python3 obsidian_to_logseq_org.py --vault ./obsidian --graph .

Key behaviors:
- Markdown lists ('-', '*', '+', and task list '- [ ]') become Logseq blocks '* ...'
- Headings '#', '##', ... become blocks '* Heading' with a :heading: property
- YAML frontmatter becomes Logseq properties as ':key: value' at top of file

Limitations (by design; avoids accidental data loss):
- Does not attempt to fully convert all Markdown features into perfect Org.
- Does not interpret Dataview/Tasks/callouts beyond keeping them as text.
- Attachments are not moved; links are kept as-is.

This script is intentionally "safe" and conservative: it focuses on producing
Logseq-readable block structure.

"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Tuple


SKIP_DIR_NAMES = {
    ".obsidian",
    ".trash",
    ".space",
    ".makemd",
    ".stfolder",
    "logseq",  # if someone points vault at a graph root, we don't want to recurse into logseq internals
    "pages",
    "journals",
    "assets",
}


DAILY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DAILY_ALT_RE = re.compile(r"^\d{4}_\d{2}_\d{2}$")  # some users have YYYY_MM_DD

MD_TASK_RE = re.compile(r"^(\s*)([-*+])\s+\[( |x|X)\]\s+(.*)$")
MD_BULLET_RE = re.compile(r"^(\s*)([-*+])\s+(.*)$")
MD_ORDERED_RE = re.compile(r"^(\s*)\d+\.\s+(.*)$")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
YAML_FENCE_RE = re.compile(r"^---\s*$")


def _norm_space(s: str) -> str:
    return s.replace("\t", "  ")


def _strip_md_emphasis(text: str) -> str:
    # Keep italics/bold markers. Logseq handles *bold* / /italic/ in Org,
    # but MD uses **bold** and *italic*.
    # We'll do a minimal conversion:
    # - convert **bold** -> *bold*
    # - convert *italic* or _italic_ -> /italic/
    # Conservative: only convert when both sides exist on the same token.
    text = re.sub(r"\*\*([^*]+)\*\*", r"*\1*", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"/\1/", text)
    text = re.sub(r"_([^_]+)_", r"/\1/", text)
    return text


def _md_link_to_orgish(text: str) -> str:
    # Preserve Obsidian [[Page]] refs as-is.
    # Convert standard markdown links [text](url) -> [[url][text]] (Org style).
    # This is optional but helps.
    def repl(m: re.Match) -> str:
        label = m.group(1).strip()
        url = m.group(2).strip()
        # Avoid converting images ![alt](url) because those start with !
        return f"[[{url}][{label}]]"

    # negative lookbehind to avoid image syntax ![alt](url)
    return re.sub(r"(?<!\!)\[([^\]]+)\]\(([^)]+)\)", repl, text)


def _sanitize_property_key(k: str) -> str:
    k = k.strip().strip(":")
    k = re.sub(r"\s+", "-", k)
    k = re.sub(r"[^A-Za-z0-9_.-]", "", k)
    return k.lower()


def _parse_yaml_frontmatter(lines: List[str]) -> Tuple[dict, int]:
    """
    If file begins with YAML frontmatter:
    ---
    key: value
    ---
    returns (props, end_index_exclusive).
    Otherwise ({}, 0).
    Very conservative; doesn't handle nested YAML.
    """
    if not lines:
        return {}, 0
    if not YAML_FENCE_RE.match(lines[0]):
        return {}, 0

    props: dict = {}
    i = 1
    while i < len(lines):
        if YAML_FENCE_RE.match(lines[i]):
            return props, i + 1
        raw = lines[i].rstrip("\n")
        if not raw.strip():
            i += 1
            continue
        # key: value
        m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*:\s*(.*)\s*$", raw)
        if m:
            k = _sanitize_property_key(m.group(1))
            v = m.group(2).strip()
            # strip quotes
            v = re.sub(r'^"(.*)"$', r"\1", v)
            v = re.sub(r"^'(.*)'$", r"\1", v)
            props[k] = v
        i += 1

    # Unclosed frontmatter -> treat as none
    return {}, 0


def _indent_to_level(indent: str, tabstop: int = 2) -> int:
    """
    Convert leading whitespace to nesting level.
    For Logseq blocks, 0 indent => level 1 ('*')
    2 spaces => level 2 ('**'), etc.
    """
    s = _norm_space(indent)
    n = 0
    for ch in s:
        if ch == " ":
            n += 1
    return max(0, n // tabstop)


def _is_daily_stem(stem: str) -> bool:
    return bool(DAILY_RE.match(stem) or DAILY_ALT_RE.match(stem))


def _daily_stem_to_date(stem: str) -> Optional[str]:
    """
    Normalize YYYY-MM-DD or YYYY_MM_DD -> YYYY-MM-DD if valid date.
    """
    if DAILY_RE.match(stem):
        candidate = stem
    elif DAILY_ALT_RE.match(stem):
        candidate = stem.replace("_", "-")
    else:
        return None
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
        return candidate
    except ValueError:
        return None


@dataclass(frozen=True)
class ConvertOptions:
    vault: Path
    graph: Path
    preserve_folders: bool
    overwrite: bool
    dry_run: bool
    in_place: bool


class Converter:
    def __init__(self, opts: ConvertOptions) -> None:
        self.opts = opts
        self.pages_dir = opts.graph / "pages"
        self.journals_dir = opts.graph / "journals"

    def run(self) -> None:
        self._ensure_graph_dirs()
        md_files = list(self._iter_md_files(self.opts.vault))
        if not md_files:
            print(f"No .md files found under vault: {self.opts.vault}", file=sys.stderr)
            return

        collisions = self._detect_collisions(md_files)
        if collisions:
            print("ERROR: Multiple notes would map to the same output path.", file=sys.stderr)
            for out_path, sources in sorted(collisions.items(), key=lambda x: str(x[0])):
                print(f"  {out_path}:", file=sys.stderr)
                for s in sources:
                    print(f"    - {s}", file=sys.stderr)
            print("Fix by renaming notes or run with --preserve-folders.", file=sys.stderr)
            sys.exit(2)

        for src in md_files:
            out = self._compute_output_path(src)
            self._convert_one(src, out)

    def _ensure_graph_dirs(self) -> None:
        if self.opts.dry_run:
            return
        self.pages_dir.mkdir(parents=True, exist_ok=True)
        self.journals_dir.mkdir(parents=True, exist_ok=True)

    def _iter_md_files(self, root: Path) -> Iterator[Path]:
        root = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root):
            # prune dirs
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
            for fn in filenames:
                if not fn.lower().endswith(".md"):
                    continue
                yield Path(dirpath) / fn

    def _detect_collisions(self, md_files: List[Path]) -> dict:
        """
        If preserve_folders is False, output names depend only on filename stem, which can collide.
        """
        outputs: dict[Path, List[Path]] = {}
        for src in md_files:
            out = self._compute_output_path(src)
            outputs.setdefault(out, []).append(src)

        collisions = {k: v for k, v in outputs.items() if len(v) > 1}
        return collisions

    def _compute_output_path(self, src: Path) -> Path:
        rel = src.relative_to(self.opts.vault.resolve())
        stem = src.stem

        daily = _daily_stem_to_date(stem)
        if daily:
            return self.journals_dir / f"{daily}.org"

        if self.opts.preserve_folders:
            # preserve subfolders (excluding root), but under pages/
            # Example: vault/Areas/Health.md -> pages/Areas/Health.org
            return self.pages_dir / rel.with_suffix(".org")
        else:
            # flatten into pages/
            return self.pages_dir / f"{stem}.org"

    def _convert_one(self, src: Path, out: Path) -> None:
        if out.exists() and not self.opts.overwrite:
            print(f"SKIP (exists): {out}")
            return

        if self.opts.dry_run:
            print(f"DRY: {src} -> {out}")
            return

        out.parent.mkdir(parents=True, exist_ok=True)

        text = src.read_text(encoding="utf-8", errors="replace")
        org = self._md_to_logseq_org(text, source_path=src)

        tmp = out.with_suffix(out.suffix + ".tmp")
        tmp.write_text(org, encoding="utf-8")
        tmp.replace(out)

        print(f"OK: {src} -> {out}")

        if self.opts.in_place:
            # In-place mode means: you are converting within a graph folder
            # and you may want to keep the vault copy. We do NOT delete sources.
            pass

    def _md_to_logseq_org(self, md: str, source_path: Path) -> str:
        """
        Convert markdown string into Logseq-ish org:
        - Everything becomes blocks (star-prefixed lines).
        - Code fences preserved as blocks with literal lines inside.
        """
        lines = md.splitlines(keepends=False)

        props, start_idx = _parse_yaml_frontmatter([l + "\n" for l in lines])
        # _parse_yaml_frontmatter expects newlines; we gave them. Convert back.
        # start_idx is in terms of that list; same length as lines.
        body = lines[start_idx:] if start_idx else lines

        out_lines: List[str] = []
        if props:
            # Put properties at top as Logseq page properties (works in org files)
            # Format: :key: value
            for k, v in props.items():
                out_lines.append(f":{k}: {v}")
            out_lines.append("")  # blank line

        in_code = False
        code_fence = None  # ``` or ~~~
        pending_para: List[str] = []
        current_level_for_para = 0  # nesting level for paragraph continuation

        def flush_paragraph_as_block() -> None:
            nonlocal pending_para, current_level_for_para
            if not pending_para:
                return
            text = " ".join([p.strip() for p in pending_para if p.strip()])
            text = _md_link_to_orgish(_strip_md_emphasis(text))
            stars = "*" * (1 + current_level_for_para)
            out_lines.append(f"{stars} {text}")
            pending_para = []
            current_level_for_para = 0

        def emit_block(level: int, text: str) -> None:
            flush_paragraph_as_block()
            text = _md_link_to_orgish(_strip_md_emphasis(text.rstrip()))
            stars = "*" * (1 + max(0, level))
            out_lines.append(f"{stars} {text}".rstrip())

        def emit_raw_line(level: int, raw: str) -> None:
            # For code blocks, keep indentation but ensure it's a child block
            flush_paragraph_as_block()
            stars = "*" * (1 + max(0, level))
            # Preserve raw exactly (except we avoid trailing whitespace explosion)
            out_lines.append(f"{stars} {raw.rstrip()}")

        for raw in body:
            line = raw.rstrip("\n")
            # Normalize Windows CR
            if line.endswith("\r"):
                line = line[:-1]

            # Code fences
            if not in_code:
                m_fence = re.match(r"^\s*(```+|~~~+)\s*(.*)$", line)
                if m_fence:
                    flush_paragraph_as_block()
                    in_code = True
                    code_fence = m_fence.group(1)
                    lang = (m_fence.group(2) or "").strip()
                    # Logseq will render code fences inside blocks; we keep them literally.
                    emit_block(0, f"{code_fence}{(' ' + lang) if lang else ''}")
                    continue
            else:
                # inside code
                if re.match(r"^\s*" + re.escape(code_fence) + r"\s*$", line):
                    emit_block(0, code_fence)
                    in_code = False
                    code_fence = None
                    continue
                # emit code line as child block to keep single-line blocks
                emit_raw_line(1, line)
                continue

            # horizontal rule or separator
            if YAML_FENCE_RE.match(line.strip()):
                # treat as a blank line divider
                flush_paragraph_as_block()
                out_lines.append("")
                continue

            # Blank line => end paragraph
            if not line.strip():
                flush_paragraph_as_block()
                out_lines.append("")
                continue

            # Headings (#, ##) => blocks with heading property.
            m_h = MD_HEADING_RE.match(line)
            if m_h:
                level = len(m_h.group(1)) - 1  # '#' => 0 -> '*', '##' => 1 -> '**'
                title = m_h.group(2).strip()
                emit_block(level, title)
                # Add heading property on the next lines as Logseq expects (same block level)
                # In Logseq Org "heading blocks", you can annotate:
                # :PROPERTIES:
                # :heading: N
                # :END:
                # We'll emit properties as child blocks to avoid confusion with heading nesting.
                stars = "*" * (1 + level + 1)
                out_lines.append(f"{stars} :PROPERTIES:")
                out_lines.append(f"{stars} :heading: {len(m_h.group(1))}")
                out_lines.append(f"{stars} :END:")
                continue

            # Task list
            m_task = MD_TASK_RE.match(line)
            if m_task:
                indent, _, checked, rest = m_task.groups()
                lvl = _indent_to_level(indent)
                state = "DONE" if checked.lower() == "x" else "TODO"
                emit_block(lvl, f"{state} {rest.strip()}")
                continue

            # Unordered list
            m_b = MD_BULLET_RE.match(line)
            if m_b:
                indent, _, rest = m_b.groups()
                lvl = _indent_to_level(indent)
                emit_block(lvl, rest.strip())
                continue

            # Ordered list -> blocks too, keep the marker as text prefix "1."
            m_o = MD_ORDERED_RE.match(line)
            if m_o:
                indent, rest = m_o.groups()
                lvl = _indent_to_level(indent)
                emit_block(lvl, rest.strip())
                continue

            # Special: Logseq/Obsidian properties already in content, like "id:: ..."
            # We'll keep them but make them blocks.
            if re.match(r"^\s*[A-Za-z0-9_.-]+::\s+.+$", line):
                emit_block(0, line.strip())
                continue

            # Otherwise: accumulate paragraph; we'll emit as a single block per paragraph.
            if not pending_para:
                current_level_for_para = 0
            pending_para.append(line)

        flush_paragraph_as_block()

        # Clean up excessive blank lines at file edges
        while out_lines and out_lines[0] == "":
            out_lines.pop(0)
        while out_lines and out_lines[-1] == "":
            out_lines.pop()

        # Ensure newline at EOF
        return "\n".join(out_lines) + "\n"


def _copy_vault_if_needed(src: Path, dest: Path) -> None:
    if dest.exists():
        return
    shutil.copytree(src, dest)


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        description="Convert an Obsidian Markdown vault into a Logseq Org graph (block-style)."
    )
    p.add_argument("--vault", required=True, type=Path, help="Path to the Obsidian vault root")
    p.add_argument("--graph", required=True, type=Path, help="Path to the Logseq graph root")
    p.add_argument(
        "--preserve-folders",
        action="store_true",
        help="Preserve vault subfolders under pages/ to avoid filename collisions",
    )
    p.add_argument("--overwrite", action="store_true", help="Overwrite existing .org outputs")
    p.add_argument("--dry-run", action="store_true", help="Print what would happen without writing files")
    p.add_argument(
        "--in-place",
        action="store_true",
        help="Indicates you're running within/alongside an existing graph; no deletion is ever performed.",
    )

    args = p.parse_args(argv)

    vault = args.vault.expanduser().resolve()
    graph = args.graph.expanduser().resolve()

    if not vault.exists() or not vault.is_dir():
        print(f"ERROR: vault path is not a directory: {vault}", file=sys.stderr)
        return 2

    if not graph.exists():
        if args.dry_run:
            print(f"DRY: would create graph dir: {graph}")
        else:
            graph.mkdir(parents=True, exist_ok=True)

    opts = ConvertOptions(
        vault=vault,
        graph=graph,
        preserve_folders=args.preserve_folders,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
        in_place=args.in_place,
    )

    Converter(opts).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
