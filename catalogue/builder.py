"""Coordinate discovery, assembly, rendering and final link validation."""

import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from . import DOCS, metadata, references, rendering, REPO_URL, SITE, tools
from .documentation import DocumentTarget, validate_site_links
from .sections import build_section, resolve_main_dependency
from .source_cache import build_cache


def build_catalogue(site_dir=SITE, docs_dir=DOCS, offline=False, repo_url=REPO_URL, source_ref="main"):
    docs_dir = Path(docs_dir).resolve()
    destination = Path(site_dir)
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise ValueError(f"Catalogue output must be a directory: {destination}")
    destination = destination.resolve()
    for source in (docs_dir, docs_dir.parent / "data_managers", Path(__file__).resolve().parent):
        source = source.resolve()
        if source.is_relative_to(destination) or destination.is_relative_to(source):
            raise ValueError(f"Catalogue output overlaps catalogue input: {source}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(
        dir=destination.parent, prefix=f".{destination.name}-build-", ignore_cleanup_errors=True,
    ) as directory:
        staged = Path(directory) / "site"
        with build_cache():
            sections = _build_catalogue(staged, docs_dir, offline, repo_url, source_ref)
        _publish(staged, destination)
    if Path(directory).exists():
        logging.warning("Published %s, but temporary files remain in %s", destination, directory)
    return sections


def _publish(staged, destination):
    """Keep the previous site recoverable until the validated replacement is in place."""
    backup_dir = destination.with_name(f".{destination.name}.previous")
    # An exclusive directory also prevents concurrent publishers from moving each other's output.
    try:
        backup_dir.mkdir()
    except FileExistsError as error:
        raise RuntimeError(f"Another publication or recovery is pending at {backup_dir}") from error
    previous = backup_dir / "site"
    try:
        if destination.exists():
            destination.rename(previous)
        staged.rename(destination)
    finally:
        if not destination.exists() and previous.exists():
            previous.rename(destination)
        # Release the shared marker before cleaning retired files in the private build directory.
        backup_dir.rename(staged.parent / "retired")


def _build_catalogue(site_dir, docs_dir, offline, repo_url, source_ref):
    repo_url = repo_url.rstrip("/")
    if not metadata._is_http_url(repo_url):
        raise ValueError("repo_url must be an absolute http(s) URL")
    if not source_ref.strip():
        raise ValueError("source_ref must not be empty")
    badges = metadata.load_badges(repo_url, source_ref)
    roots = (docs_dir, docs_dir.parent / "data_managers")
    entries = [
        (folder, metadata.load_metadata(folder), list(tools.discover_tools(folder)))
        for root in roots if root.is_dir()
        for folder in sorted(root.iterdir()) if folder.is_dir()
    ]
    for folder, entry_metadata, tool_files in entries:
        if tool_files and not (folder / ".shed.yml").is_file():
            raise ValueError(f"{folder / '.shed.yml'}: file is required for implemented entries")
        resolve_main_dependency(folder, entry_metadata, tool_files)
    table_references = references.reference_tables(entries)
    sections = []
    for folder, entry_metadata, tool_files in entries:
        section = build_section(
            folder, entry_metadata, tool_files, table_references,
            offline=offline, repo_url=repo_url, source_ref=source_ref,
        )
        sections.append(section)

    slugs = [section["slug"] for section in sections]
    duplicates = sorted({value for value in slugs if slugs.count(value) > 1})
    if duplicates:
        raise ValueError(f"Duplicate catalogue slugs: {', '.join(duplicates)}")

    page_links = {}
    for section, (folder, _, _) in zip(sections, entries):
        overview = site_dir / section["slug"] / "index.html"
        page_links[folder.resolve()] = page_links[(folder / "README.md").resolve()] = DocumentTarget(overview)
        for wrapper in section["wrappers"]:
            page_links[(folder / wrapper["file"]).resolve()] = DocumentTarget(overview, wrapper["anchor"])

    references.link_manager_software(sections)
    rendering.clean(site_dir)
    for section, (folder, entry_metadata, _) in zip(sections, entries):
        rendering.render_section(
            section, folder, entry_metadata, badges, site_dir, page_links,
            offline=offline, repo_url=repo_url, source_ref=source_ref,
        )
    sections.sort(key=lambda section: section["title"].casefold())
    rendering.render_index_page(sections, badges, site_dir, offline=offline, repo_url=repo_url)
    validate_site_links(site_dir)
    return sections
