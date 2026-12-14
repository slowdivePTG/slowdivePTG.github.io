// Three-state theme control: follow the browser, or pin light/dark.
//
// The head bootstrap already set `data-theme` (the effective palette) and
// `data-theme-preference` (the stored choice) before first paint. This file
// only handles interaction, persistence and live system changes.
(function () {
    "use strict";

    var STORAGE_KEY = "theme-preference";
    var root = document.documentElement;
    var button = document.getElementById("theme-toggle");
    var darkQuery = window.matchMedia
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;

    function systemTheme() {
        return darkQuery && darkQuery.matches ? "dark" : "light";
    }

    function readPreference() {
        try {
            var stored = window.localStorage.getItem(STORAGE_KEY);
            if (stored === "light" || stored === "dark" || stored === "system") {
                return stored;
            }
        } catch (error) {
            // Fall through to the default when storage is unavailable.
        }
        return "system";
    }

    function savePreference(preference) {
        try {
            window.localStorage.setItem(STORAGE_KEY, preference);
        } catch (error) {
            // The in-memory preference still works for this page.
        }
    }

    var preference = readPreference();

    // Cycle: auto -> the opposite of the system theme -> that system theme
    // pinned -> auto. The first click therefore always changes the palette,
    // and every state is reachable.
    function nextPreference(current) {
        var system = systemTheme();
        if (current === "system") {
            return system === "dark" ? "light" : "dark";
        }
        if (current !== system) {
            return system;
        }
        return "system";
    }

    function describe(current) {
        if (current === "system") {
            return "Theme: automatic (" + systemTheme() + ")";
        }
        return "Theme: " + current + " (pinned)";
    }

    function updateButton() {
        if (!button) {
            return;
        }
        var next = nextPreference(preference);
        var action =
            next === "system"
                ? "follow the browser setting"
                : "switch to " + next;
        var label = describe(preference) + ". Activate to " + action + ".";
        button.setAttribute("aria-label", label);
        button.setAttribute("title", label);
    }

    function apply(next, persist) {
        preference = next;
        var theme = next === "system" ? systemTheme() : next;

        // Set the effective theme first: the visitor map and the citation
        // globes watch this attribute and should never see a stale palette.
        if (root.getAttribute("data-theme") !== theme) {
            root.setAttribute("data-theme", theme);
        }
        if (root.getAttribute("data-theme-preference") !== next) {
            root.setAttribute("data-theme-preference", next);
        }
        if (persist) {
            savePreference(next);
        }
        updateButton();
    }

    if (button) {
        button.addEventListener("click", function () {
            apply(nextPreference(preference), true);
        });
    }

    if (darkQuery) {
        var onSystemChange = function () {
            if (preference === "system") {
                apply("system", false);
            } else {
                // The pinned theme stays put, but the next click may differ
                // now that the system theme has changed.
                updateButton();
            }
        };
        if (darkQuery.addEventListener) {
            darkQuery.addEventListener("change", onSystemChange);
        } else if (darkQuery.addListener) {
            darkQuery.addListener(onSystemChange);
        }
    }

    // Keep tabs in sync when the preference is changed elsewhere.
    window.addEventListener("storage", function (event) {
        if (event.key === STORAGE_KEY || event.key === null) {
            apply(readPreference(), false);
        }
    });

    // Restore from the back-forward cache with the current stored choice.
    window.addEventListener("pageshow", function (event) {
        if (event.persisted) {
            apply(readPreference(), false);
        }
    });

    apply(preference, false);
})();
