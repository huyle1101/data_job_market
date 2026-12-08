(() => {
    "use strict";

    if (window.JarvisCore) return;

    const STORAGE_KEY = "jarvis.currentSession";
    const HISTORY_TURNS_SENT = 16;

    // Render the limited Markdown subset the model is allowed to use:
    // **bold**, "- " bullet lines, blank lines between blocks.
    // Built with createElement/textContent only (never innerHTML), so model output cannot inject HTML.
    function renderInline(parent, line) {
        line.split(/\*\*(.+?)\*\*/g).forEach((part, index) => {
            if (!part) return;
            if (index % 2 === 1) {
                const strong = document.createElement("strong");
                strong.textContent = part;
                parent.appendChild(strong);
            } else {
                parent.appendChild(document.createTextNode(part));
            }
        });
    }

    function renderRichText(text) {
        const root = document.createElement("div");
        root.className = "jarvis-rich";
        let list = null;

        String(text).split("\n").forEach((rawLine) => {
            const line = rawLine.trim();
            if (!line) {
                list = null;
                return;
            }
            if (line.startsWith("- ")) {
                if (!list) {
                    list = document.createElement("ul");
                    root.appendChild(list);
                }
                const item = document.createElement("li");
                renderInline(item, line.slice(2));
                list.appendChild(item);
                return;
            }
            list = null;
            const paragraph = document.createElement("p");
            renderInline(paragraph, line);
            root.appendChild(paragraph);
        });

        return root;
    }

    // options: { userLabel, extraClass }
    function appendMessage(container, role, text, options = {}) {
        const message = document.createElement("article");
        const avatar = document.createElement("div");
        const bubble = document.createElement("div");

        message.className = `jarvis-message jarvis-message-${role} ${options.extraClass || ""}`.trim();
        avatar.className = "jarvis-avatar";
        bubble.className = "jarvis-bubble";

        if (role === "assistant") {
            avatar.classList.add("jarvis-avatar-icon");
            avatar.setAttribute("aria-label", "Faro");
            bubble.appendChild(renderRichText(text));
        } else {
            const paragraph = document.createElement("p");
            avatar.textContent = options.userLabel || "";
            paragraph.textContent = text;
            bubble.appendChild(paragraph);
        }

        message.append(avatar, bubble);
        container.appendChild(message);
        container.scrollTop = container.scrollHeight;

        return message;
    }

    // labels: { sourcesText, jobLinkLabel }
    function appendSources(container, sources, labels = {}) {
        if (!Array.isArray(sources) || !sources.length) return;

        const wrapper = document.createElement("section");
        const heading = document.createElement("p");
        const list = document.createElement("div");

        wrapper.className = "jarvis-sources";
        heading.className = "jarvis-sources-title";
        list.className = "jarvis-source-list";
        heading.textContent = labels.sourcesText || "";

        sources.forEach((source) => {
            const link = document.createElement("a");
            const title = document.createElement("strong");
            const meta = document.createElement("span");
            const cities = Array.isArray(source.cities)
                ? source.cities.join(", ")
                : "";

            link.className = "jarvis-source-card";
            link.href = source.url;
            link.setAttribute(
                "aria-label",
                `${labels.jobLinkLabel || ""}: ${source.title || "Job"}`
            );

            title.textContent = source.title || "Job";
            meta.textContent = [source.company_name, cities]
                .filter(Boolean)
                .join(" · ");

            link.append(title, meta);
            list.appendChild(link);
        });

        wrapper.append(heading, list);
        container.appendChild(wrapper);
        container.scrollTop = container.scrollHeight;
    }

    // Returns { ok, status, data }. Never throws on a non-JSON body;
    // still throws on network failure (caller shows its error text).
    async function requestJson(url, { method = "GET", csrfToken, body } = {}) {
        const headers = { "X-Requested-With": "XMLHttpRequest" };
        if (csrfToken) headers["X-CSRFToken"] = csrfToken;
        if (body !== undefined) headers["Content-Type"] = "application/json";

        const response = await fetch(url, {
            method,
            headers,
            body: body === undefined ? undefined : JSON.stringify(body),
        });

        let data = {};
        try {
            data = await response.json();
        } catch (error) {
            data = {};
        }

        return {
            ok: response.ok && data.ok === true,
            status: response.status,
            data,
        };
    }

    // When history saving is off the server stores nothing, so the browser
    // sends the recent turns itself (history) to keep follow-up questions working.
    function sendQuestion({ url, csrfToken, question, sessionId, history }) {
        const body = { question };
        if (sessionId) body.session_id = sessionId;
        if (history && history.length) body.history = history.slice(-HISTORY_TURNS_SENT);
        return requestJson(url, { method: "POST", csrfToken, body });
    }

    // ---- "Save chat history" switch (signed-in users) ------------------
    // Every switch on the page (Faro page + bubble) mirrors the same setting.
    const historyPref = {
        isOff() {
            const toggle = document.querySelector("[data-faro-history-toggle]");
            return Boolean(toggle) && !toggle.checked;
        },
    };

    function applyHistoryPref(saveHistory) {
        document.querySelectorAll("[data-faro-history-toggle]").forEach((toggle) => {
            toggle.checked = saveHistory;
        });
        document.querySelectorAll("[data-faro-privacy]").forEach((notice) => {
            notice.classList.toggle("is-history-off", !saveHistory);
        });
        document.dispatchEvent(
            new CustomEvent("faro:historypref", { detail: { saveHistory } })
        );
    }

    function csrfFromPage() {
        const field = document.querySelector('[name="csrfmiddlewaretoken"]');
        return field ? field.value : "";
    }

    document.addEventListener("change", async (event) => {
        const toggle = event.target.closest && event.target.closest("[data-faro-history-toggle]");
        if (!toggle) return;

        const saveHistory = toggle.checked;
        applyHistoryPref(saveHistory);
        toggle.disabled = true;

        try {
            const { ok } = await requestJson(toggle.dataset.url, {
                method: "POST",
                csrfToken: csrfFromPage(),
                body: { save_history: saveHistory },
            });
            if (!ok) throw new Error("failed");
        } catch (error) {
            applyHistoryPref(!saveHistory);
            window.alert(toggle.dataset.errorText || "Could not update the setting.");
        } finally {
            toggle.disabled = false;
        }
    });

    // Template URLs end in ".../0/..."; swap the 0 for a real id.
    function urlFor(template, id) {
        return template.replace("/0/", `/${id}/`);
    }

    // The conversation currently open, shared by the Faro page and the bubble.
    const storedSession = {
        get() {
            try {
                const value = Number(window.localStorage.getItem(STORAGE_KEY));
                return Number.isInteger(value) && value > 0 ? value : null;
            } catch (error) {
                return null;
            }
        },
        set(id) {
            try {
                if (id) {
                    window.localStorage.setItem(STORAGE_KEY, String(id));
                } else {
                    window.localStorage.removeItem(STORAGE_KEY);
                }
            } catch (error) {
                /* storage unavailable: history still works, just not shared */
            }
        },
    };

    window.JarvisCore = {
        renderRichText,
        appendMessage,
        appendSources,
        requestJson,
        sendQuestion,
        historyPref,
        urlFor,
        storedSession,
    };
})();
