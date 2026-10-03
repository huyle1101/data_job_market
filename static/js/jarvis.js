(() => {
    const form = document.getElementById("jarvisForm");

    if (!form) return;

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
    let hasConversation = false;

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

    function scrollToBottom() {
        messages.scrollTop = messages.scrollHeight;
    }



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

    function appendMessage(role, text, extraClass = "") {
        const message = document.createElement("article");
        const avatar = document.createElement("div");
        const bubble = document.createElement("div");
        const paragraph = document.createElement("p");

        message.className = `jarvis-message jarvis-message-${role} ${extraClass}`.trim();
        avatar.className = "jarvis-avatar";
        bubble.className = "jarvis-bubble";

        if (role === "assistant") {
            avatar.classList.add("jarvis-avatar-icon");
            avatar.setAttribute("aria-label", "J.A.R.V.I.S.");
            avatar.textContent = "";
        } else {
            avatar.textContent = form.dataset.userLabel;
        }

        if (role === "assistant") {
            bubble.appendChild(renderRichText(text));
        } else {
            paragraph.textContent = text;
            bubble.appendChild(paragraph);
        }
        message.append(avatar, bubble);
        messages.appendChild(message);
        scrollToBottom();

        return message;
    }

    function appendSources(sources) {
        if (!Array.isArray(sources) || !sources.length) return;

        const container = document.createElement("section");
        const heading = document.createElement("p");
        const list = document.createElement("div");

        container.className = "jarvis-sources";
        heading.className = "jarvis-sources-title";
        list.className = "jarvis-source-list";
        heading.textContent = form.dataset.sourcesText;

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
                `${form.dataset.jobLinkLabel}: ${source.title || "Job"}`
            );

            title.textContent = source.title || "Job";
            meta.textContent = [source.company_name, cities]
                .filter(Boolean)
                .join(" · ");

            link.append(title, meta);
            list.appendChild(link);
        });

        container.append(heading, list);
        messages.appendChild(container);
        scrollToBottom();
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
            const response = await fetch(form.dataset.chatUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfToken,
                    "X-Requested-With": "XMLHttpRequest",
                },
                body: JSON.stringify({ question }),
            });

            const data = await response.json();
            loadingMessage.remove();

            if (!response.ok || !data.ok) {
                throw new Error(data.error || form.dataset.errorText);
            }

            appendMessage("assistant", data.answer);
            appendSources(data.sources);
        } catch (error) {
            loadingMessage.remove();
            appendMessage(
                "assistant",
                error.message || form.dataset.errorText
            );
        } finally {
            setLoading(false);
            input.focus();
            scrollToBottom();
        }
    });

    input.addEventListener("input", resizeInput);

    input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            form.requestSubmit();
        }
    });

    setGreeting();
    resizeInput();
})();