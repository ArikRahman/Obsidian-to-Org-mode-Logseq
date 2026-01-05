<file_path>
obsidian_to_logseq_org/README.md
</file_path>

<edit_description>
Create a README.md file for the obsidian_to_logseq_org project
</edit_description>

# Obsidian to Logseq Org Converter

A Python script to convert an Obsidian Markdown vault into a Logseq Org graph using block-style Org mode.

## Description

This tool transforms Obsidian notes into Logseq-compatible Org files where each "block" is represented as a line starting with `*` (or `**`, `***`, etc., for nesting). It preserves Obsidian page references like `[[Page]]` and routes daily notes into `journals/YYYY-MM-DD.org`, while placing other notes into `pages/`.

The converter is designed to be safe and conservative, focusing on producing readable block structures without attempting to fully convert all Markdown features.

## Features

- Converts Markdown lists (`-`, `*`, `+`, and task lists `- [ ]`) into Logseq blocks (`* ...`)
- Transforms headings (`#`, `##`, etc.) into blocks with `:heading:` properties
- Handles YAML frontmatter as Logseq properties (`:key: value`)
- Preserves Obsidian `[[Page]]` references
- Routes daily notes (e.g., `2023-01-01.md`) to `journals/2023-01-01.org`
- Optional preservation of folder structure under `pages/` to avoid filename collisions
- Dry-run mode to preview changes
- In-place conversion support

## Installation

No installation required. Ensure you have Python 3 installed. The script can be run directly.

## Usage

```bash
python3 obsidian_to_logseq_org.py --vault /path/to/obsidian --graph /path/to/logseq-graph [options]
```

### Arguments

- `--vault` (required): Path to the Obsidian vault root directory.
- `--graph` (required): Path to the Logseq graph root directory.
- `--preserve-folders`: Preserve vault subfolders under `pages/` to avoid filename collisions.
- `--overwrite`: Overwrite existing `.org` output files.
- `--dry-run`: Print what would happen without writing files.
- `--in-place`: Run within an existing graph; no source files are deleted.

### Examples

Convert an Obsidian vault into a new Logseq graph, preserving folders:

```bash
python3 obsidian_to_logseq_org.py \
  --vault /path/to/obsidian \
  --graph /path/to/logseq-graph \
  --preserve-folders
```

Convert a vault already inside your graph folder:

```bash
python3 obsidian_to_logseq_org.py --vault ./obsidian --graph . --in-place
```

Preview changes without writing files:

```bash
python3 obsidian_to_logseq_org.py \
  --vault /path/to/obsidian \
  --graph /path/to/logseq-graph \
  --dry-run
```

## Key Behaviors

- Markdown emphasis: Converts `**bold**` to `*bold*` and `*italic*` or `_italic_` to `/italic/`.
- Links: Preserves `[[Page]]` refs; converts `[text](url)` to `[[url][text]]`.
- Code blocks: Preserved as blocks with literal content.
- Tasks: `- [ ]` becomes `* TODO`, `- [x]` becomes `* DONE`.
- Properties: YAML frontmatter and inline `key:: value` become `:key: value`.

## Limitations

- Does not fully convert all Markdown features into perfect Org.
- Does not interpret Dataview, Tasks plugins, or callouts beyond keeping them as text.
- Attachments are not moved; links remain as-is.
- Conservative approach to avoid data loss.

## License

MIT License