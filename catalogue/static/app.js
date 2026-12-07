document.addEventListener("alpine:init", function () {
    "use strict";

    Alpine.data("catalogue", function () {
        return {
            entries: [],
            selectedKinds: [],
            shown: 0,
            visible: {},
            // Search expansion is temporary; only clicks change the user's choices.
            opened: {},
            expanded: {},

            init() {
                // Refs are registered before init() runs, so the first render is already filtered.
                this.entries = JSON.parse(this.$refs.entries.textContent);
                const types = new URLSearchParams(window.location.search).getAll("type");
                this.selectedKinds = ["tool", "single-tool", "suite", "data-manager"].filter(kind => types.includes(kind));
                this.applyFilters();
            },

            applyFilters() {
                // Read the input directly so browser-restored values survive initialisation.
                const query = (this.$refs.search.value || "").toLowerCase().trim();
                const visible = {};
                const expanded = {};
                let shown = 0;
                this.entries.forEach((entry) => {
                    const matches =
                        (query === "" || entry.search.includes(query)) &&
                        (this.selectedKinds.length === 0 || this.isKindSelected(entry.kind));
                    visible[entry.slug] = matches;
                    expanded[entry.slug] = matches && (query !== "" || this.opened[entry.slug] === true);
                    if (matches) {
                        shown += 1;
                    }
                });
                this.visible = visible;
                this.expanded = expanded;
                this.shown = shown;
            },

            isKindSelected(kind) {
                // Older Tools bookmarks include both individual tools and suites.
                return this.selectedKinds.includes(kind) || (this.selectedKinds.includes("tool") && kind !== "data-manager");
            },

            selectKind(kind) {
                let kinds = this.selectedKinds;
                if (kinds.includes("tool") && kind !== "data-manager") {
                    // Narrow a legacy Tools bookmark to its individually selectable filters.
                    kinds = ["single-tool", "suite", ...kinds.filter(value => value === "data-manager")];
                }
                this.selectedKinds = kinds.includes(kind) ? kinds.filter(value => value !== kind) : [...kinds, kind];
                const url = new URL(window.location.href);
                url.searchParams.delete("type");
                for (const selected of this.selectedKinds) {
                    url.searchParams.append("type", selected);
                }
                window.history.replaceState(null, "", url);
                this.applyFilters();
            },

            isVisible(slug) {
                return this.visible[slug] !== false;
            },

            isExpanded(slug) {
                return this.expanded[slug] === true;
            },

            toggleSuite(slug) {
                const open = !this.isExpanded(slug);
                this.opened[slug] = open;
                this.expanded[slug] = open;
            },
        };
    });
});

function revealWrapper() {
    let fragment;
    try {
        fragment = decodeURIComponent(window.location.hash.slice(1));
    } catch {
        return;
    }
    let target = document.getElementById(fragment) || document.getElementsByName(fragment)[0];
    if (fragment && !target) {
        const panels = document.querySelectorAll("details.wrapper-member");
        if (panels.length === 1) {
            target = document.getElementById(panels[0].id + "-help-" + fragment);
        }
    }
    const wrapper = target && target.closest("details.wrapper-member");
    if (wrapper) {
        wrapper.open = true;
        target.scrollIntoView({behavior: "instant"});
    }
}

window.addEventListener("hashchange", revealWrapper);
revealWrapper();
