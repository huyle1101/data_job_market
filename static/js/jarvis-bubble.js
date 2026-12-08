(() => {
    const core = window.JarvisCore;
    const widget = document.getElementById("jarvisBubble");

    if (!widget || !core) return;

    const toggle = document.getElementById("jarvisBubbleToggle");
    const panel = document.getElementById("jarvisBubblePanel");
    const messages = document.getElementById("jarvisBubbleMessages");
    const hint = document.getElementById("jarvisBubbleHint");
    const form = document.getElementById("jarvisBubbleForm");
    const input = document.getElementById("jarvisBubbleQuestion");
    const newChatButton = document.getElementById("jarvisBubbleNew");
    const closeButton = document.getElementById("jarvisBubbleClose");
    const scrim = document.getElementById("jarvisBubbleScrim");
    const submitButton = form.querySelector('button[type="submit"]');
    const csrfToken = form.querySelector('[name="csrfmiddlewaretoken"]').value;

    // Guests chat normally but nothing is stored: no session id, no restore.
    const isSignedIn = widget.dataset.signedIn === "true";
    const messageOptions = { userLabel: widget.dataset.userLabel };
    const sourceLabels = {
        sourcesText: widget.dataset.sourcesText,
        jobLinkLabel: widget.dataset.jobLinkLabel,
    };

    let sessionId = null;
    let transcript = [];
    let restored = false;
    let busy = false;

    function appendMessage(role, text, extraClass = "") {
        hint.hidden = true;
        return core.appendMessage(messages, role, text, { ...messageOptions, extraClass });
    }

    function appendSources(sources) {
        core.appendSources(messages, sources, sourceLabels);
    }

    function setBusy(value) {
        busy = value;
        input.disabled = value;
        submitButton.disabled = value;
        widget.classList.toggle("is-loading", value);
    }

    // Grow with the text up to MAX_INPUT_HEIGHT; the scrollbar only appears once the cap is hit.
    const MAX_INPUT_HEIGHT = 110;

    function resizeInput() {
        input.style.height = "auto";
        const full = input.scrollHeight;
        // While the panel is hidden scrollHeight is 0: let the CSS size the field instead of collapsing it.
        if (!full) {
            input.style.height = "";
            return;
        }
        input.style.height = `${Math.min(full, MAX_INPUT_HEIGHT)}px`;
        input.style.overflowY = full > MAX_INPUT_HEIGHT ? "auto" : "hidden";
    }

    function setSession(id) {
        sessionId = id;
        if (isSignedIn) core.storedSession.set(id);
    }

    function newChat() {
        if (busy) return;

        messages.replaceChildren();
        transcript = [];
        hint.hidden = false;
        setSession(null);
        input.focus();
    }

    // Reopen the conversation that is currently open on the Faro page (if any).
    async function restore() {
        if (restored || !isSignedIn || core.historyPref.isOff()) return;
        restored = true;

        const storedId = core.storedSession.get();
        if (!storedId) return;

        try {
            const { ok, status, data } = await core.requestJson(
                core.urlFor(widget.dataset.sessionUrl, storedId)
            );

            if (!ok) {
                // 404: deleted, or it belongs to another account on this browser.
                if (status === 404) core.storedSession.set(null);
                return;
            }

            (data.messages || []).forEach((item) => {
                appendMessage(item.role, item.content);
                if (item.role === "assistant") appendSources(item.sources);
            });
            transcript = (data.messages || []).map(({ role, content }) => ({ role, content }));
            sessionId = storedId;
        } catch (error) {
            restored = false;
        }
    }

    function openPanel() {
        panel.hidden = false;
        widget.classList.add("is-open");
        resizeInput();
        toggle.setAttribute("aria-expanded", "true");
        // The floating button doubles as the close button while the panel is open.
        toggle.setAttribute("aria-label", toggle.dataset.closeLabel || "Close");
        restore().then(() => {
            messages.scrollTop = messages.scrollHeight;
            // Do not pop the on-screen keyboard on touch devices.
            if (window.matchMedia("(pointer: fine)").matches) input.focus();
        });
    }

    function closePanel() {
        panel.hidden = true;
        widget.classList.remove("is-open");
        toggle.setAttribute("aria-expanded", "false");
        toggle.setAttribute("aria-label", toggle.dataset.openLabel || "Open Faro chat");
        toggle.focus();
    }

    toggle.addEventListener("click", () => {
        if (panel.hidden) {
            openPanel();
        } else {
            closePanel();
        }
    });

    closeButton.addEventListener("click", closePanel);
    newChatButton.addEventListener("click", newChat);
    if (scrim) scrim.addEventListener("click", closePanel);

    // Suggestions in the empty state send straight away.
    widget.querySelectorAll(".jv-suggest").forEach((button) => {
        button.addEventListener("click", () => {
            if (busy) return;
            input.value = button.dataset.question || button.textContent.trim();
            resizeInput();
            form.requestSubmit();
        });
    });

    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !panel.hidden) closePanel();
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();

        const question = input.value.trim();

        if (!question || busy) return;

        appendMessage("user", question);
        input.value = "";
        resizeInput();
        setBusy(true);

        const loadingMessage = appendMessage(
            "assistant",
            widget.dataset.loadingText,
            "jarvis-message-loading"
        );

        try {
            const { ok, status, data } = await core.sendQuestion({
                url: widget.dataset.chatUrl,
                csrfToken,
                question,
                sessionId,
                history: core.historyPref.isOff() ? transcript : null,
            });
            loadingMessage.remove();

            if (!ok) {
                if (status === 404 && sessionId) setSession(null);
                throw new Error(data.error || widget.dataset.errorText);
            }

            appendMessage("assistant", data.answer);
            appendSources(data.sources);
            transcript.push(
                { role: "user", content: question },
                { role: "assistant", content: data.answer || "" }
            );

            if (data.session_id) setSession(data.session_id);
        } catch (error) {
            loadingMessage.remove();
            appendMessage("assistant", error.message || widget.dataset.errorText);
        } finally {
            setBusy(false);
            input.focus();
        }
    });

    input.addEventListener("input", resizeInput);

    input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            form.requestSubmit();
        }
    });

    document.addEventListener("faro:historypref", () => setSession(null));

    resizeInput();
})();
