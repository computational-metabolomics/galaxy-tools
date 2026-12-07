"""Relationships between Galaxy data-table providers and consumers."""

import xml.etree.ElementTree as ET

from .sections import section_name, slug, wrapper_url


def link_manager_software(sections):
    """Show consuming tools' software without treating it as an installer requirement."""
    consumers = {
        wrapper["page_url"]: wrapper
        for section in sections for wrapper in section["wrappers"] if not wrapper["is_data_manager"]
    }

    def software_for(wrappers):
        by_pin = {}
        for wrapper in wrappers:
            for table in wrapper["tables"]:
                for link in table["links"]:
                    consumer = consumers[link["page_url"]]
                    main = consumer["main_dependency"]
                    if main and main["name"] != "python":
                        by_pin.setdefault((main["name"], main["version"]), {})[link["page_url"]] = consumer

        packages = []
        for (name, version), users in by_pin.items():
            pins = [user["main_dependency"] for user in users.values()]
            licences = {pin["license"] for pin in pins if pin.get("license")}
            channels = {pin["channel"] for pin in pins if pin.get("channel")}
            sources = []
            for pin in pins:
                for source in pin.get("sources", []):
                    if source not in sources:
                        sources.append(dict(source))
            packages.append({
                "name": name, "version": version, "sources": sources,
                "channel": next(iter(channels)) if len(channels) == 1 else None,
                "license": next(iter(licences)) if len(licences) == 1 and len(channels) <= 1 else None,
                "tools": [{"name": user["name"], "page_url": url} for url, user in users.items()],
            })
        return packages

    for section in sections:
        if section["kind"] == "data-manager":
            for wrapper in section["wrappers"]:
                wrapper["tool_software"] = software_for([wrapper])
            wrappers = section["wrappers"]
            section["tool_software"] = wrappers[0]["tool_software"] if len(wrappers) == 1 else software_for(wrappers)


def reference_tables(entries):
    """Link providers and consumers by their native Galaxy table declarations."""
    wrappers = {}
    for folder, metadata, tool_files in entries:
        section_slug = slug(section_name(folder, metadata, tool_files))
        for path, data in tool_files:
            wrappers[path.resolve()] = {
                "name": data["name"],
                "page_url": wrapper_url(section_slug, data),
                "is_data_manager": data["is_data_manager"],
                "tables": set(data["data_tables"]),
            }
        for config in folder.rglob("data_manager_conf.xml"):
            for manager in ET.parse(config).getroot().findall("data_manager"):
                path = (config.parent / manager.get("tool_file", "")).resolve()
                if path not in wrappers or not wrappers[path]["is_data_manager"]:
                    raise ValueError(f"{config}: unknown data-manager wrapper: {path}")
                wrappers[path]["tables"] = {
                    table.attrib["name"] for table in manager.findall("data_table")
                }
    return {
        path: [
            {"name": table, "links": [
                {"name": other["name"], "page_url": other["page_url"]}
                for other in wrappers.values()
                if other["is_data_manager"] != wrapper["is_data_manager"]
                and table in other["tables"]
            ]}
            for table in sorted(wrapper["tables"])
        ]
        for path, wrapper in wrappers.items()
    }
