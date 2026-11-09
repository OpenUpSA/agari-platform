/* Progressive enhancement for the admin JSON viewer (apps.core.widgets).
 *
 * The tree is rendered by the server and the raw text area is a plain
 * <details>, so a schema can be read and saved without any of this. What it
 * adds is the toolbar: expand and collapse, filter keys, copy, and switching
 * between the tree and the raw JSON.
 */
(() => {
    "use strict";

    const READY = "json-viewer-ready";
    const STATUS_TIMEOUT = 3000;

    // Cloning an inline row to add another one copies the ready class along with
    // the markup but not the listeners, so the "already wired up" guard has to
    // track elements rather than trust the class.
    const wired = new WeakSet();

    const on = (root, selector) => root.querySelector(selector);
    const all = (root, selector) => Array.from(root.querySelectorAll(selector));

    /** Write a transient message to the viewer's status line. */
    function say(container, message) {
        const status = on(container, "[data-json-viewer-status]");
        if (!status) return;
        window.clearTimeout(Number(status.dataset.timer || 0));
        status.textContent = message || "";
        if (message) {
            status.dataset.timer = String(
                window.setTimeout(() => {
                    status.textContent = "";
                }, STATUS_TIMEOUT)
            );
        }
    }

    function rawPane(container) {
        return on(container, "[data-json-viewer-raw]");
    }

    /** Open or close the raw JSON pane, keeping the toggle button honest. */
    function setRaw(container, open, focus) {
        const pane = rawPane(container);
        if (!pane) return;
        pane.open = open;
        const button = on(container, '[data-json-viewer-action="toggle-raw"]');
        if (button) button.setAttribute("aria-pressed", open ? "true" : "false");
        if (open && focus) {
            const textarea = on(pane, "textarea");
            if (textarea) textarea.focus();
        }
    }

    function setBranches(tree, open) {
        if (!tree) return;
        all(tree, "details.json-viewer-node").forEach((branch) => {
            branch.open = open;
        });
    }

    /** Whether a node's own key or text contains `needle` (lower case). */
    function hitsNode(node, needle) {
        const key = (node.dataset.jsonKey || "").toLowerCase();
        if (key.includes(needle)) return true;
        const summary = on(node, ":scope > .json-viewer-summary");
        const text = (summary || node).textContent || "";
        return text.toLowerCase().includes(needle);
    }

    /**
     * Hide everything that does not match, show the branches leading to what
     * does, and expand those. Returns how many nodes matched by themselves.
     */
    function filterTree(tree, needle) {
        let hits = 0;

        const walk = (node) => {
            const own = hitsNode(node, needle);
            const children = on(node, ":scope > .json-viewer-children");
            let below = false;
            if (children) {
                for (const child of children.children) {
                    if (walk(child)) below = true;
                }
            }
            const visible = own || below;
            node.hidden = !visible;
            if (visible && children) node.open = true;
            if (own) hits += 1;
            return visible;
        };

        for (const node of tree.children) walk(node);
        return hits;
    }

    /** Copy the raw JSON, falling back to a selection on non-secure origins. */
    function copy(container) {
        const pane = rawPane(container);
        const textarea = pane && on(pane, "textarea");
        if (!textarea) return;

        const done = (ok) =>
            say(container, ok ? container.dataset.labelCopied : container.dataset.labelSelect);

        const select = () => {
            setRaw(container, true, true);
            textarea.select();
            let ok = false;
            try {
                ok = document.execCommand("copy");
            } catch (error) {
                ok = false;
            }
            textarea.setSelectionRange(textarea.value.length, textarea.value.length);
            done(ok);
        };

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(textarea.value).then(() => done(true), select);
        } else {
            select();
        }
    }

    function initFilter(container, tree) {
        const input = on(container, "[data-json-viewer-filter]");
        if (!input || !tree) return;

        // Filtering hides nodes and opens the branches leading to what matched.
        // Snapshot the tree as it was when filtering started so that clearing
        // the box puts it back — including leaves, which filtering also hides.
        // Taken at the first keystroke rather than on load, so an Expand all
        // done before the filter survives the round trip.
        let snapshot = null;

        input.addEventListener("input", () => {
            const needle = input.value.trim().toLowerCase();
            if (!needle) {
                if (snapshot) {
                    snapshot.forEach(([node, open]) => {
                        node.hidden = false;
                        node.open = open;
                    });
                    snapshot = null;
                }
                say(container, "");
                return;
            }
            if (!snapshot) {
                snapshot = all(tree, ".json-viewer-node").map((node) => [node, node.open]);
            }
            say(container, filterTree(tree, needle) ? "" : container.dataset.labelNoMatch);
        });
    }

    function init(container) {
        if (wired.has(container)) return;
        wired.add(container);
        container.classList.add(READY);

        const tree = on(container, "[data-json-viewer-tree]");
        const pane = rawPane(container);

        container.addEventListener("click", (event) => {
            const target = event.target instanceof Element ? event.target : null;
            const button = target && target.closest("[data-json-viewer-action]");
            if (!button) return;
            const action = button.dataset.jsonViewerAction;
            if (action === "expand-all") setBranches(tree, true);
            else if (action === "collapse-all") setBranches(tree, false);
            else if (action === "copy") copy(container);
            else if (action === "toggle-raw" && pane) setRaw(container, !pane.open, true);
        });

        if (pane) {
            pane.addEventListener("toggle", () => {
                const button = on(container, '[data-json-viewer-action="toggle-raw"]');
                if (button) button.setAttribute("aria-pressed", pane.open ? "true" : "false");
            });
        }

        initFilter(container, tree);
    }

    function initAll() {
        all(document, "[data-json-viewer]").forEach(init);
    }

    function start() {
        initAll();
        // Django's "add another" rows arrive after this script has run.
        if (typeof MutationObserver !== "undefined") {
            new MutationObserver((records) => {
                for (const record of records) {
                    for (const node of record.addedNodes) {
                        if (!(node instanceof Element)) continue;
                        if (node.matches("[data-json-viewer]")) init(node);
                        all(node, "[data-json-viewer]").forEach(init);
                    }
                }
            }).observe(document.documentElement, { childList: true, subtree: true });
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
