"""Render catalogue pages and copy their static assets."""

import re
import shutil
from copy import deepcopy
from datetime import date
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from lxml import html
from markupsafe import escape, Markup

from . import dependencies, REPO_URL, sections, STATIC, TEMPLATES
from .documentation import DocumentContext, render_document
from .metadata import _is_http_url, README_HINT


env = Environment(
    loader=FileSystemLoader(TEMPLATES),
    autoescape=select_autoescape(("html", "xml")),
)
env.tests["prerelease"] = dependencies._is_prerelease
env.tests["http_url"] = _is_http_url
index_template = env.get_template("index.html")
tool_template = env.get_template("tool.html")
redirect_template = env.get_template("redirect.html")


def detail_software_rows(requirements, main_dependency, related_software=(), is_data_manager=False):
    """Combine installed packages and version-matched source details for one table."""
    rows = {}
    packages = list(related_software) if is_data_manager else ([main_dependency] if main_dependency else [])
    for requirement in requirements:
        if is_data_manager and requirement["name"].casefold() == "python":
            continue
        key = (requirement["name"], requirement.get("version"))
        if key not in rows:
            rows[key] = deepcopy(requirement)
            rows[key]["role"] = "Installer dependency" if is_data_manager else "Dependency"
        else:
            row = rows[key]
            for field, value in requirement.items():
                if not row.get(field):
                    row[field] = deepcopy(value)
                elif field == "license" and value and value != row[field]:
                    row[field] = f"{row[field]}; {value}"

    ordered_keys = []
    for package in packages:
        if is_data_manager and package["name"].casefold() == "python":
            continue
        key = (package["name"], package.get("version"))
        if key not in rows:
            rows[key] = deepcopy(package)
            rows[key]["role"] = "Related software" if is_data_manager else "Software"
        row = rows[key]
        for field, value in package.items():
            if field == "sources":
                row.setdefault("sources", [])
                row["sources"].extend(deepcopy(source) for source in value if source not in row["sources"])
            elif field == "license":
                if not row.get("license") and (not row.get("channel") or row["channel"] == package.get("channel")):
                    row["license"] = value
            elif field not in row:
                row[field] = deepcopy(value)
        if not is_data_manager:
            row["role"] = "Software"
        if key not in ordered_keys:
            ordered_keys.append(key)

    for key, row in rows.items():
        row.setdefault("latest_version", row.get("latest"))
        if not row.get("sources") and row.get("channel_url"):
            row["sources"] = [{
                "label": row.get("channel"), "url": row["channel_url"],
                "version": row.get("latest_version"), "newer": row.get("out_of_date"),
            }]
        row.setdefault("sources", [])
        if key not in ordered_keys:
            ordered_keys.append(key)
    return [rows[key] for key in ordered_keys]


env.globals["detail_software_rows"] = detail_software_rows


def render_readme(path, context=None, text=None):
    if text is None:
        text = path.read_text(encoding="utf8")
    rendered = render_document(
        text, "markdown", path, context=context, id_prefix="readme-",
        title_anchor=bool(re.match(r"\A\s*#\s+[^\n]+", text)),
    )
    document = html.fragment_fromstring(str(rendered), create_parent="div")
    # The generated software summary already presents these catalogue hints.
    for paragraph in document.findall("p"):
        if README_HINT.match(paragraph.text_content().strip()):
            paragraph.drop_tree()
    return _inner_html(document)


def _inner_html(document):
    return escape(document.text or "") + Markup("".join(
        html.tostring(child, encoding="unicode") for child in document
    ))


def add_document_links(rendered, links):
    """Add missing resource links to a rendered document's sources section."""
    document = html.fragment_fromstring(str(rendered), create_parent="div")
    linked = {url.rstrip("/") for url in document.xpath(".//a/@href")}
    missing = []
    for link in links:
        url = link["url"]
        if not _is_http_url(url) or url.rstrip("/") in linked:
            continue
        missing.append(link)
        linked.add(url.rstrip("/"))
    if not missing:
        return Markup(rendered)

    children = list(document)
    source_index = next((
        index for index, child in enumerate(children)
        if child.tag == "h2" and child.text_content().strip().casefold() == "sources and licence"
    ), None)
    if source_index is None:
        used_ids = set(document.xpath(".//@id | .//a/@name"))
        heading_id = "sources-and-licence"
        suffix = 1
        while heading_id in used_ids:
            heading_id = f"sources-and-licence-{suffix}"
            suffix += 1
        heading = html.Element("h2", id=heading_id)
        heading.text = "Sources and licence"
        document.append(heading)
        insert_at = len(document)
    else:
        insert_at = next((
            index for index in range(source_index + 1, len(children))
            if children[index].tag == "h2"
        ), len(children))

    resource_list = html.Element("ul")
    for link in missing:
        item = html.Element("li")
        anchor = html.Element("a", href=link["url"], target="_blank", rel="noopener noreferrer")
        anchor.text = str(link["name"])
        item.append(anchor)
        resource_list.append(item)
    document.insert(insert_at, resource_list)
    return _inner_html(document)


def _split_readme_overview(rendered):
    """Use a leading Overview as the introduction, retaining document anchors."""
    document = html.fragment_fromstring(str(rendered), create_parent="div")
    children = list(document)
    for index, heading in enumerate(children):
        if heading.tag == "span" and not heading.text_content().strip():
            continue  # The README title is rendered as an anchor.
        if heading.tag != "h2" or heading.text_content().strip().casefold() != "overview":
            break
        if heading.xpath(".//*[@id or @name or @href]"):
            break  # Keep custom heading links and anchors in the original body.
        end = next((i for i in range(index + 1, len(children)) if children[i].tag == "h2"), len(children))
        if not any(child.text_content().strip() or len(child) for child in children[index + 1:end]):
            break
        introduction = html.Element("div")
        # The page title introduces this text; keep the Overview link target.
        heading.tag = "span"
        heading.text = ""
        for child in list(heading):
            heading.remove(child)
        for child in children[:end]:
            introduction.append(child)
        return _inner_html(introduction), _inner_html(document)
    return Markup(""), rendered


def _split_readme_usage(rendered):
    """Move a leading Usage section above generated details without rewriting it."""
    document = html.fragment_fromstring(str(rendered), create_parent="div")
    children = list(document)
    for index, heading in enumerate(children):
        if heading.tag == "span" and not heading.text_content().strip():
            continue
        if heading.tag != "h2" or heading.text_content().strip().casefold() != "usage":
            break
        end = next((i for i in range(index + 1, len(children)) if children[i].tag == "h2"), len(children))
        if not any(child.text_content().strip() or len(child) for child in children[index + 1:end]):
            break
        usage = html.Element("div")
        for child in children[:end]:
            usage.append(child)
        return _inner_html(usage), _inner_html(document)
    return Markup(""), rendered


def _readme_references(document):
    """Give documented citations and sources stable targets for inline and legacy links."""
    references = {}
    in_references = False
    for child in document:
        if child.tag == "h2":
            heading = child.text_content().strip().casefold()
            in_references = heading in {"acknowledgements", "citations", "references"}
            if heading == "sources and licence" and child.get("id") != "sources-and-licence":
                if not document.xpath(".//*[@id='sources-and-licence']"):
                    child.append(html.Element("span", id="sources-and-licence"))
        elif in_references and child.tag in {"ul", "ol"}:
            for item in child.findall("li"):
                links = [
                    link for link in item.xpath(".//a[@href]")
                    if urlsplit(link.get("href")).hostname in {"doi.org", "dx.doi.org"}
                ]
                if len(links) != 1:
                    continue
                link, = links
                doi = unquote(urlsplit(link.get("href")).path.lstrip("/")).casefold()
                if doi not in references and re.fullmatch(r"10\.\d{4,9}/\S+", doi):
                    anchor = item.get("id") or f"reference-{len(references) + 1}"
                    item.set("id", anchor)
                    references[doi] = {"anchor": anchor, "title": link.text_content().strip() or doi}
    return references


def _unlinked_assets(asset_links, rendered):
    if not asset_links:
        return []
    document = html.fragment_fromstring(str(rendered), create_parent="div")
    linked = {url.rstrip("/") for url in document.xpath(".//a/@href")}
    return [link for link in asset_links if link["url"].rstrip("/") not in linked]


def clean(site_dir):
    if site_dir.exists():
        shutil.rmtree(site_dir)
    site_dir.mkdir(parents=True)
    shutil.copytree(STATIC, site_dir / "static")
    (site_dir / ".nojekyll").write_text("", encoding="utf8")


def _shared_context(badges, repo_url, offline):
    return {
        "asset_version": sha256((STATIC / "style.css").read_bytes() + (STATIC / "app.js").read_bytes()).hexdigest()[:12],
        "now": date.today(),
        "offline": offline,
        "repo_url": repo_url,
        "repo_name": urlsplit(repo_url).path.strip("/").replace("/", " / "),
        "badges": badges,
    }


def _entry_readme(section, metadata, context):
    folder = context.folder
    _, source_path, ref = sections.source_location(folder, context.source_ref)
    entry_licence = (folder / "LICENSE").is_file()
    licence = f"{source_path}/LICENSE" if entry_licence else "LICENSE"
    resources = [
        {"name": "Wrapper licence: " + ("Entry licence" if entry_licence else "MIT"),
         "url": f"{context.repo_url}/blob/{ref}/{licence}"},
        {"name": "Wrapper source on GitHub", "url": section["source_url"]},
    ]
    if metadata.get("homepage"):
        resources.append({"name": "Project homepage", "url": metadata["homepage"]})
    rendered = render_readme(folder / "README.md", context, metadata["readme_source"])
    document = html.fragment_fromstring(str(add_document_links(rendered, resources)), create_parent="div")
    references = _readme_references(document)
    overview, body = _split_readme_overview(_inner_html(document))
    usage = ""
    if section["kind"] == "tool":
        usage, body = _split_readme_usage(body)
    return {"overview_html": overview, "usage_html": usage, "readme_html": body, "citation_details": references}


def _legacy_redirect(wrapper, context):
    relative = Path(wrapper["file"]).with_suffix(".html")
    output = context.output.parent / "wrappers" / relative
    output.parent.mkdir(parents=True, exist_ok=True)
    destination = "../" * len(output.parent.relative_to(context.output.parent).parts) + "index.html"
    output.write_text(redirect_template.render(
        name=wrapper["name"], anchor=wrapper["anchor"], destination=destination,
        canonical=destination + "#" + quote(wrapper["anchor"], safe=""),
    ), encoding="utf8")


def render_section(section, folder, metadata, badges, site_dir, page_links,
                   offline=False, repo_url=REPO_URL, source_ref="main"):
    output = site_dir / section["slug"] / "index.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    repo_root, _, _ = sections.source_location(folder, source_ref)
    context = DocumentContext(folder, site_dir, output, page_links, repo_url, repo_root, source_ref)
    readme = _entry_readme(section, metadata, context)
    wrappers = []
    for wrapper in section["wrappers"]:
        help_html = render_document(
            wrapper["help"], wrapper["help_format"], folder / wrapper["file"],
            context=context, heading_offset=3, id_prefix=wrapper["anchor"] + "-help-",
        )
        wrappers.append({**wrapper, "help_html": help_html})
        _legacy_redirect(wrapper, context)

    assets = section["asset_links"]
    if assets:
        documents = [readme[key] for key in ("overview_html", "usage_html", "readme_html")]
        documents.extend(wrapper["help_html"] for wrapper in wrappers)
        assets = _unlinked_assets(assets, "".join(documents))
    output.write_text(tool_template.render(
        section, **_shared_context(badges, repo_url, offline), **readme,
        wrappers=wrappers, asset_links=assets,
    ), encoding="utf8")


def render_index_page(sections, badges, site_dir, offline=False, repo_url=REPO_URL):
    (site_dir / "index.html").write_text(
        index_template.render(
            **_shared_context(badges, repo_url, offline), sections=sections,
        ),
        encoding="utf8",
    )
