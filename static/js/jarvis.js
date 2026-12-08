(() => {
    const core = window.JarvisCore;
    const form = document.getElementById("jarvisForm");

    if (!form || !core) return;

    const shell = document.getElementById("jarvisShell");
    const hero = document.getElementById("jarvisHero");
    const greeting = document.getElementById("jarvisGreeting");
    const messages = document.getElementById("jarvisMessages");
    const input = document.getElementById("jarvisQuestion");
    const submitButton = form.querySelector('button[type="submit"]');
    const submitLabel = submitButton.querySelector("span");
    const csrfToken = form.querySelector('[name="csrfmiddlewaretoken"]').value;
    const userName = document.getElementById("jarvisUserName").textContent.trim() || "there";
    const greetings = [...document.querySelectorAll("#jarvisGreetings [data-greeting]")]
        .map((item) => item.dataset.greeting)
        .filter(Boolean);
    const suggestionButtons = [
        ...document.querySelectorAll("[data-jarvis-prompt]")
    ];

    // History sidebar: only rendered for signed-in users, so these are null for guests.
    const historyPanel = document.getElementById("jarvisHistory");
    const historyList = document.getElementById("jarvisHistoryList");
    const newChatButton = document.getElementById("jarvisNewChat");
    const hideButton = document.getElementById("jarvisHistoryToggle");
    const openButton = document.getElementById("jarvisHistoryOpen");
    const scrim = document.getElementById("jarvisHistoryScrim");

    const COLLAPSED_KEY = "jarvis.historyCollapsed";
    const mobileQuery = window.matchMedia
        ? window.matchMedia("(max-width: 900px)")
        : { matches: false, addEventListener() {} };

    const messageOptions = { userLabel: form.dataset.userLabel };
    const sourceLabels = {
        sourcesText: form.dataset.sourcesText,
        jobLinkLabel: form.dataset.jobLinkLabel,
    };
    let hasConversation = false;
    let sessionId = null;
    // The open conversation as plain turns; sent to the server only while history saving is off.
    let transcript = [];

    function appendMessage(role, text, extraClass = "") {
        return core.appendMessage(messages, role, text, { ...messageOptions, extraClass });
    }

    function appendSources(sources) {
        core.appendSources(messages, sources, sourceLabels);
    }

    function setGreeting() {
        if (!greetings.length) return;

        const selected = greetings[Math.floor(Math.random() * greetings.length)];
        greeting.textContent = selected.replaceAll("{name}", userName);
    }

    function startConversation() {
        if (hasConversation) return;

        hasConversation = true;
        shell.classList.add("has-conversation");
        hero.setAttribute("aria-hidden", "true");
    }

    function setLoading(isLoading) {
        shell.classList.toggle("is-loading", isLoading);
        input.disabled = isLoading;
        submitButton.disabled = isLoading;
        submitLabel.textContent = isLoading
            ? form.dataset.loadingText
            : submitButton.dataset.defaultLabel;
    }

    function resizeInput() {
        input.style.height = "auto";
        input.style.height = `${Math.min(input.scrollHeight, 140)}px`;
    }

    function fillSuggestedPrompt(prompt) {
        input.value = prompt;
        resizeInput();
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
    }

    // ---- Sidebar layout: desktop rail (remembered) / mobile drawer -----

    function readCollapsed() {
        try {
            return window.localStorage.getItem(COLLAPSED_KEY) === "1";
        } catch (error) {
            return false;
        }
    }

    function storeCollapsed(collapsed) {
        try {
            if (collapsed) {
                window.localStorage.setItem(COLLAPSED_KEY, "1");
            } else {
                window.localStorage.removeItem(COLLAPSED_KEY);
            }
        } catch (error) {
            /* preference just isn't remembered */
        }
    }

    function syncToggle() {
        if (!hideButton) return;

        const expanded = mobileQuery.matches
            ? true
            : !historyPanel.classList.contains("is-collapsed");
        const label = expanded
            ? hideButton.dataset.hideLabel
            : hideButton.dataset.showLabel;

        hideButton.setAttribute("aria-expanded", String(expanded));
        hideButton.setAttribute("aria-label", label);
        hideButton.title = label;
    }

    function openDrawer() {
        historyPanel.classList.add("is-open");
        scrim.classList.add("is-visible");
        hideButton.focus();
    }

    function closeDrawer() {
        if (!historyPanel) return;

        const wasOpen = historyPanel.classList.contains("is-open");
        historyPanel.classList.remove("is-open");
        scrim.classList.remove("is-visible");
        if (wasOpen && mobileQuery.matches && openButton) openButton.focus();
    }

    function applyLayout() {
        if (mobileQuery.matches) {
            historyPanel.classList.remove("is-collapsed");
        } else {
            historyPanel.classList.toggle("is-collapsed", readCollapsed());
            historyPanel.classList.remove("is-open");
            scrim.classList.remove("is-visible");
        }
        syncToggle();
    }

    // ---- History (signed-in users) ------------------------------------

    function markActive() {
        if (!historyList) return;

        historyList.querySelectorAll(".jarvis-history-row").forEach((row) => {
            row.classList.toggle("is-active", Number(row.dataset.id) === sessionId);
        });
    }

    function setSession(id) {
        sessionId = id;
        core.storedSession.set(id);
        markActive();
    }

    // Today / Yesterday / Previous 7 days / Earlier, from the local calendar day.
    function groupLabel(isoString) {
        const date = new Date(isoString);
        if (Number.isNaN(date.getTime())) return historyPanel.dataset.labelOlder;

        const today = new Date();
        today.setHours(0, 0, 0, 0);
        date.setHours(0, 0, 0, 0);
        const days = Math.round((today - date) / 86400000);

        if (days <= 0) return historyPanel.dataset.labelToday;
        if (days === 1) return historyPanel.dataset.labelYesterday;
        if (days <= 7) return historyPanel.dataset.labelWeek;
        return historyPanel.dataset.labelOlder;
    }

    function trashIcon() {
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        const path = document.createElementNS(ns, "path");

        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("class", "jarvis-history-icon");
        svg.setAttribute("aria-hidden", "true");
        path.setAttribute("d", "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3");
        svg.appendChild(path);

        return svg;
    }

    function renderHistory(sessions) {
        historyList.replaceChildren();

        if (!sessions.length) {
            const empty = document.createElement("li");
            empty.className = "jarvis-history-empty";
            empty.textContent = historyPanel.dataset.emptyText;
            historyList.appendChild(empty);
            return;
        }

        let currentGroup = null;

        sessions.forEach((item) => {
            const label = groupLabel(item.updated_at);

            if (label !== currentGroup) {
                const heading = document.createElement("li");
                heading.className = "jarvis-history-group";
                heading.textContent = label;
                historyList.appendChild(heading);
                currentGroup = label;
            }

            const row = document.createElement("li");
            const open = document.createElement("button");
            const remove = document.createElement("button");

            row.className = "jarvis-history-row";
            row.dataset.id = item.id;

            open.type = "button";
            open.className = "jarvis-history-open";
            open.textContent = item.title;
            open.title = item.title;

            remove.type = "button";
            remove.className = "jarvis-history-delete";
            remove.setAttribute("aria-label", historyPanel.dataset.deleteLabel);
            remove.title = historyPanel.dataset.deleteLabel;
            remove.appendChild(trashIcon());

            row.append(open, remove);
            historyList.appendChild(row);
        });

        markActive();
    }

    async function refreshHistory() {
        if (!historyList) return;

        try {
            const { ok, data } = await core.requestJson(historyPanel.dataset.sessionsUrl);
            if (ok) renderHistory(data.sessions || []);
        } catch (error) {
            /* the list is a convenience; chatting still works */
        }
    }

    function resetConversation() {
        messages.replaceChildren();
        transcript = [];
        hasConversation = false;
        shell.classList.remove("has-conversation");
        hero.removeAttribute("aria-hidden");
        setGreeting();
        setSession(null);
        input.focus();
        closeDrawer();
    }

    async function openSession(id) {
        if (shell.classList.contains("is-loading")) return;

        try {
            const { ok, status, data } = await core.requestJson(
                core.urlFor(historyPanel.dataset.sessionUrl, id)
            );

            if (!ok) {
                if (status === 404) refreshHistory();
                startConversation();
                appendMessage("assistant", historyPanel.dataset.loadErrorText);
                return;
            }

            messages.replaceChildren();
            startConversation();
            (data.messages || []).forEach((item) => {
                appendMessage(item.role, item.content);
                if (item.role === "assistant") appendSources(item.sources);
            });
            transcript = (data.messages || []).map(({ role, content }) => ({ role, content }));
            // With saving off, a reopened conversation is read-only history: new turns are not added to it.
            setSession(core.historyPref.isOff() ? null : id);
            closeDrawer();
            input.focus();
        } catch (error) {
            startConversation();
            appendMessage("assistant", historyPanel.dataset.loadErrorText);
        }
    }

    async function deleteSession(id) {
        if (!window.confirm(historyPanel.dataset.confirmText)) return;

        try {
            const { ok } = await core.requestJson(
                core.urlFor(historyPanel.dataset.deleteUrl, id),
                { method: "POST", csrfToken, body: {} }
            );

            if (ok && sessionId === id) {
                resetConversation();
            } else if (ok && core.storedSession.get() === id) {
                core.storedSession.set(null);
            }
        } catch (error) {
            /* leave the list as is; the next refresh shows the truth */
        }

        refreshHistory();
    }

    if (historyList) {
        historyList.addEventListener("click", (event) => {
            const row = event.target.closest(".jarvis-history-row");
            if (!row) return;

            const id = Number(row.dataset.id);

            if (event.target.closest(".jarvis-history-delete")) {
                deleteSession(id);
            } else if (event.target.closest(".jarvis-history-open")) {
                openSession(id);
            }
        });

        newChatButton.addEventListener("click", resetConversation);

        hideButton.addEventListener("click", () => {
            if (mobileQuery.matches) {
                closeDrawer();
                return;
            }

            const collapsed = historyPanel.classList.toggle("is-collapsed");
            storeCollapsed(collapsed);
            syncToggle();
        });

        if (openButton) openButton.addEventListener("click", openDrawer);
        if (scrim) scrim.addEventListener("click", closeDrawer);

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && historyPanel.classList.contains("is-open")) {
                closeDrawer();
            }
        });

        mobileQuery.addEventListener("change", applyLayout);
        applyLayout();

        // "View stored history" in the privacy notice: reveal and highlight the sidebar.
        function showStoredHistory() {
            if (mobileQuery.matches) {
                openDrawer();
            } else if (historyPanel.classList.contains("is-collapsed")) {
                historyPanel.classList.remove("is-collapsed");
                storeCollapsed(false);
                syncToggle();
            }
            historyPanel.classList.remove("is-highlighted");
            void historyPanel.offsetWidth;
            historyPanel.classList.add("is-highlighted");
        }

        document.querySelectorAll("[data-open-history]").forEach((button) => {
            button.addEventListener("click", showStoredHistory);
        });

        if (new URLSearchParams(window.location.search).get("history") === "open") {
            showStoredHistory();
        }
    }

    // ---- Composer -----------------------------------------------------

    suggestionButtons.forEach((button) => {
        button.addEventListener("click", () => {
            const prompt = button.dataset.jarvisPrompt?.trim();

            if (prompt) {
                fillSuggestedPrompt(prompt);
            }
        });
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();

        const question = input.value.trim();

        if (!question) return;

        startConversation();
        appendMessage("user", question);

        input.value = "";
        resizeInput();
        setLoading(true);

        const loadingMessage = appendMessage(
            "assistant",
            form.dataset.loadingText,
            "jarvis-message-loading"
        );

        try {
            const { ok, status, data } = await core.sendQuestion({
                url: form.dataset.chatUrl,
                csrfToken,
                question,
                sessionId,
                history: core.historyPref.isOff() ? transcript : null,
            });
            loadingMessage.remove();

            if (!ok) {
                // The stored conversation no longer exists (deleted elsewhere): start fresh next time.
                if (status === 404 && sessionId) setSession(null);
                throw new Error(data.error || form.dataset.errorText);
            }

            appendMessage("assistant", data.answer);
            appendSources(data.sources);
            transcript.push(
                { role: "user", content: question },
                { role: "assistant", content: data.answer || "" }
            );

            if (data.session_id) {
                setSession(data.session_id);
                refreshHistory();
            }
        } catch (error) {
            loadingMessage.remove();
            appendMessage(
                "assistant",
                error.message || form.dataset.errorText
            );
        } finally {
            setLoading(false);
            input.focus();
            messages.scrollTop = messages.scrollHeight;
        }
    });

    input.addEventListener("input", resizeInput);

    input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            form.requestSubmit();
        }
    });

    // Switching history saving on or off starts storing (or stops storing) from the next question.
    document.addEventListener("faro:historypref", () => setSession(null));

    setGreeting();
    resizeInput();
    refreshHistory();
})();
