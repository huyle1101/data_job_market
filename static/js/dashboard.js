/* Dashboard page: loads the numbers of the open tab and draws them with ECharts. */
(() => {
    const root = document.getElementById("dashboard");
    if (!root || !window.echarts) return;

    const read = id => JSON.parse(document.getElementById(id).textContent);
    const labels = read("dashLabels");
    const levels = read("dashLevels");
    const text = read("dashText");
    const locale = root.dataset.lang === "vi" ? "vi-VN" : "en-US";
    const form = document.getElementById("dashFilters");
    const clearButton = document.getElementById("dashClear");
    const message = document.getElementById("dashMessage");
    const dateFilter = form.querySelector("[data-date]");
    const monthFilter = form.querySelector("[data-month]");
    const months = [...monthFilter.querySelectorAll("input")];  // newest first; the newest has no value
    const tabs = [...root.querySelectorAll("[role=tab]")];
    const animation = !matchMedia("(prefers-reduced-motion: reduce)").matches;

    /* A job position keeps its colour whatever the filters are. */
    const LINE_COLORS = {
        "Data Analytics": "#257DE0",
        "Data Engineering": "#F47230",
        "Data Science": "#00B894",
        "AI Specialist": "#F2A600",
        "Business Intelligence": "#EE7FAC",
        "Machine Learning": "#008A17",
        "Data Architect": "#6A4CE2",
        "MLOps": "#EC4647",
        "Others": "#8A8F98",
    };
    /* Five hues whose neighbours in the ring stay apart for colour-blind readers too. */
    const LEVEL_COLORS = {
        "Intern": "#00B894",
        "Junior": "#F2A600",
        "Mid Level": "#257DE0",
        "Senior": "#A897EA",
        "Manager": "#1B4F9C",
    };
    const WORK_COLORS = {"On-site": "#257DE0", "Hybrid": "#F47230", "Remote": "#00B894"};
    const BLUE = "#257DE0";
    const style = getComputedStyle(root);
    const INK = style.getPropertyValue("--text").trim();
    const MUTED = style.getPropertyValue("--text-muted").trim();
    const LINE = style.getPropertyValue("--chart-line").trim();
    const FONT = getComputedStyle(document.body).fontFamily;

    let tab = "overview";
    let request = null;
    const plots = {};

    /* ---------- Text ---------- */

    const name = value => labels[value === null ? "Others" : value] || value;
    const number = value => value === null ? "–" : value.toLocaleString(locale);
    const millions = (value, digits = 1) =>
        value === null ? "–" : (value / 1e6).toLocaleString(locale, {maximumFractionDigits: digits});
    const money = value => value === null ? "–" : locale === "vi-VN"
        ? `${millions(value)} ${text.compact}`
        : `${millions(value)}${text.compact}`;
    /* A salary on a card: the amount, then its unit in smaller letters. */
    const salary = value => {
        if (value === null) return "–";
        const unit = cell("span", text.salaryUnit);
        unit.className = "dash-unit";
        return [money(value), " ", unit];
    };
    const percent = value => value === null ? "–" : `${value.toLocaleString(locale)}%`;
    const fill = (template, values) => template.replace(/\{(\w+)\}/g, (_, key) => values[key]);
    const asDate = iso => new Date(`${iso}T00:00:00`);
    const day = iso => iso.slice(0, 10).split("-").reverse().join("/");  // dd/mm/yyyy in both languages
    const month = (iso, size = "short") => locale === "vi-VN"
        ? `${iso.slice(5, 7)}/${iso.slice(0, 4)}`
        : asDate(iso).toLocaleDateString(locale, {month: size, year: "numeric"});
    const range = label => locale === "vi-VN" ? label.replace("M", " tr") : label;

    const cell = (tag, content) => {
        const element = document.createElement(tag);
        if (content instanceof Node) element.append(content);
        else element.textContent = content;
        return element;
    };

    /* ---------- Filters ---------- */

    const boxes = filter => [...form.querySelectorAll(`input[type=checkbox][name="${filter}"]`)];
    const picked = filter => boxes(filter).filter(box => box.checked).map(box => box.value);

    /* A click on a chart filters by what was clicked; a second click takes the filter away. */
    function pick(filter, values) {
        const now = picked(filter);
        const same = now.length === values.length && values.every(value => now.includes(value));
        boxes(filter).forEach(box => { box.checked = !same && values.includes(box.value); });
        load();
    }

    function queryString() {
        const query = new URLSearchParams();
        if (tab !== "overview") query.set("tab", tab);
        new FormData(form).forEach((value, key) => {
            if (!value || (key === "month" ? tab !== "overview" : ["from", "to"].includes(key) && tab !== "salary")) return;
            query.append(key, value);
        });
        return query;
    }

    function showFilters() {
        const chosen = months.find(radio => radio.checked);
        let active = Boolean(chosen && chosen.value) && tab === "overview";
        monthFilter.classList.toggle("is-active", active);
        monthFilter.querySelector("summary strong").textContent = chosen ? chosen.dataset.label : "";
        form.querySelectorAll(".dash-filter").forEach(filter => {
            if (filter === monthFilter) return;
            const count = filter === dateFilter
                ? Number(Boolean(form.elements.from.value || form.elements.to.value))
                : picked(filter.dataset.filter).length;
            const badge = filter.querySelector("summary b");
            badge.textContent = count;
            badge.hidden = !count;
            filter.classList.toggle("is-active", count > 0);
            active = active || count > 0;
        });
        clearButton.hidden = !active;
        showDates();
    }

    function chooseMonth(value) {
        const radio = months.find(item => item.value === value) || months[0];
        if (radio) radio.checked = true;
    }

    function readAddress() {
        const query = new URLSearchParams(location.search);
        form.querySelectorAll("input[type=checkbox]").forEach(box => {
            box.checked = query.getAll(box.name).includes(box.value);
        });
        chooseMonth(query.get("month"));
        ["from", "to"].forEach(side => {
            const value = query.get(side) || "";
            form.elements[side].value = isoDay(asDate(value)) === value ? value : "";
        });
        showTab(query.get("tab") === "salary" ? "salary" : "overview");
    }

    function showTab(next) {
        tab = next;
        tabs.forEach(button => {
            const open = button.dataset.tab === tab;
            button.setAttribute("aria-selected", open);
            button.tabIndex = open ? 0 : -1;
            document.getElementById(`panel-${button.dataset.tab}`).hidden = !open;
        });
        dateFilter.hidden = tab !== "salary";
        monthFilter.hidden = tab !== "overview";
    }

    /* ---------- Calendar of the posted date ---------- */

    const isoDay = date =>
        `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
    const daysAgo = days => {
        const date = new Date();
        date.setDate(date.getDate() - days);
        return isoDay(date);
    };
    const calendar = document.getElementById("dashCalendar");
    const dayGrid = calendar.querySelector("[data-days-grid]");
    const fields = [...dateFilter.querySelectorAll("[data-field]")];
    const presets = [...dateFilter.querySelectorAll("[data-days]")];
    const oldest = months.length ? months[months.length - 1].value : "";
    const firstDay = oldest ? `${oldest}-01` : "";  // the first month that has jobs
    let side = null;  // the end being chosen: "from", "to", or null when the calendar is closed
    let page = "";  // the month on show, as its first day

    /* Monday first; 4 January 2027 is a Monday. */
    calendar.querySelector(".dash-calendar-names").append(...[4, 5, 6, 7, 8, 9, 10].map(date => {
        const day = new Date(2027, 0, date);
        return cell("span", locale === "vi-VN"
            ? day.toLocaleDateString(locale, {weekday: "narrow"})
            : day.toLocaleDateString(locale, {weekday: "short"}).slice(0, 2));
    }));

    function showDates() {
        const from = form.elements.from.value;
        const to = form.elements.to.value;
        fields.forEach(button => {
            const value = form.elements[button.dataset.field].value;
            button.querySelector("span").textContent = value ? day(value) : "dd/mm/yyyy";
            button.classList.toggle("is-empty", !value);
            button.setAttribute("aria-expanded", button.dataset.field === side);
        });
        presets.forEach(button => button.setAttribute("aria-pressed",
            !to && from === (button.dataset.days ? daysAgo(Number(button.dataset.days)) : "")));
        calendar.hidden = !side;
        if (!side) return;

        const today = daysAgo(0);
        const start = asDate(page);
        calendar.querySelector("strong").textContent =
            locale === "vi-VN" ? `${text.month} ${month(page)}` : month(page, "long");
        calendar.querySelector("[data-step='-1']").disabled = Boolean(firstDay) && page <= firstDay;
        calendar.querySelector("[data-step='1']").disabled = page.slice(0, 7) >= today.slice(0, 7);
        const count = new Date(start.getFullYear(), start.getMonth() + 1, 0).getDate();
        const days = Array.from({length: count}, (_, index) => {
            const iso = `${page.slice(0, 8)}${String(index + 1).padStart(2, "0")}`;
            const button = cell("button", index + 1);
            button.type = "button";
            button.dataset.day = iso;
            button.disabled = iso > today;
            button.setAttribute("aria-label", day(iso));
            button.setAttribute("aria-pressed", iso === from || iso === to);
            button.classList.toggle("is-between", Boolean(from && to) && iso > from && iso < to);
            button.classList.toggle("is-today", iso === today);
            button.tabIndex = -1;
            return button;
        });
        days[0].style.gridColumnStart = (start.getDay() + 6) % 7 + 1;
        (days.find(button => button.dataset.day === form.elements[side].value) || days[0]).tabIndex = 0;
        dayGrid.replaceChildren(...days);
    }

    function openCalendar(next) {
        side = next;
        if (!side) { showDates(); return; }
        const value = form.elements.from.value && form.elements.to.value
            ? form.elements[side].value
            : form.elements.from.value || form.elements.to.value;
        page = `${(value || daysAgo(0)).slice(0, 7)}-01`;
        showDates();
    }

    function focusDay(iso) {
        if (iso > daysAgo(0) || (firstDay && iso < firstDay)) return;
        page = `${iso.slice(0, 7)}-01`;
        showDates();
        dayGrid.querySelector(`[data-day="${iso}"]`).focus();
    }

    /* After "from" the calendar goes on to "to"; an end on the wrong side of the other one clears it. */
    function chooseDay(iso) {
        const chosen = side;
        const other = chosen === "from" ? "to" : "from";
        const end = form.elements[other];
        if (end.value && (chosen === "from" ? iso > end.value : iso < end.value)) end.value = "";
        form.elements[chosen].value = iso;
        side = end.value ? null : other;
        load();
        fields.find(button => button.dataset.field === (side || chosen)).focus();
    }

    /* ---------- Drawing ---------- */

    function table(card, head, rows) {
        const element = document.createElement("table");
        const top = document.createElement("tr");
        head.forEach(title => top.append(cell("th", title)));
        element.append(cell("thead", top));
        const body = document.createElement("tbody");
        rows.forEach(row => {
            const line = document.createElement("tr");
            row.forEach((content, index) => {
                if (content instanceof HTMLTableCellElement) line.append(content);
                else line.append(cell(index ? "td" : "th", content));
            });
            body.append(line);
        });
        element.append(body);
        const box = card.querySelector(".dash-table");
        box.replaceChildren(rows.length ? element : empty());
        return box;
    }

    function empty() {
        const note = cell("p", text.empty);
        note.className = "dash-empty";
        return note;
    }

    /* One card: the chart, the same numbers as a table, what a click on it filters by,
       and what is different on a phone. */
    function draw(id, option, head, rows, onPick, narrow = {}) {
        const card = root.querySelector(`[data-chart="${id}"]`);
        const box = card.querySelector(".dash-plot");
        table(card, head, rows);
        if (!plots[id]) {
            plots[id] = echarts.init(box, null, {renderer: "svg"});
            new ResizeObserver(() => { if (box.clientWidth) plots[id].resize(); }).observe(box);
        }
        const plot = plots[id];
        plot.off("click");
        if (onPick) plot.on("click", onPick);
        const baseOption = {
            animation,
            animationDuration: 400,
            textStyle: {fontFamily: FONT, color: INK},
            title: {
                show: !rows.length, text: text.empty, left: "center", top: "middle",
                textStyle: {color: MUTED, fontSize: 13.5, fontWeight: 400},
            },
            ...option,
        };
        plot.setOption({baseOption, media: [{query: {maxWidth: 420}, option: narrow}, {option: {}}]}, {notMerge: true});
    }

    const tooltip = extra => ({
        confine: true,
        backgroundColor: "#FFFFFF",
        borderColor: LINE,
        textStyle: {color: INK, fontSize: 12.5},
        ...extra,
    });
    const valueAxis = extra => ({
        type: "value",
        axisLabel: {color: MUTED, fontSize: 12, formatter: number},
        splitLine: {lineStyle: {color: LINE}},
        splitNumber: 4,
        ...extra,
    });
    const nameAxis = (data, extra) => ({
        type: "category",
        data,
        axisLabel: {color: MUTED, fontSize: 12},
        axisLine: {lineStyle: {color: "#C9C6B6"}},
        axisTick: {show: false},
        ...extra,
    });
    const grid = extra => ({left: 8, right: 20, top: 16, bottom: 8, containLabel: true, ...extra});

    function lines(id, data, axisFormat, valueFormat) {
        const months = data.months.map(item => month(item));
        const filled = data.trend.some(line => line.values.some(value => value));
        draw(id, {
            legend: {
                show: filled, type: "scroll", top: 0, left: 0, icon: "circle", itemWidth: 9, itemHeight: 9, itemGap: 16,
                textStyle: {color: MUTED, fontSize: 12.5},
            },
            grid: grid({top: 44}),
            tooltip: tooltip({
                trigger: "axis",
                order: "valueDesc",
                axisPointer: {type: "line", lineStyle: {color: "#C9C6B6", type: "solid"}},
                valueFormatter: value => value === undefined || value === null ? "–" : valueFormat(value),
            }),
            xAxis: nameAxis(months, {show: filled, boundaryGap: false, axisLabel: {
                color: MUTED, fontSize: 12, hideOverlap: true, alignMinLabel: "left", alignMaxLabel: "right",
            }}),
            yAxis: valueAxis({axisLabel: {color: MUTED, fontSize: 12, formatter: axisFormat}}),
            series: filled ? data.trend.map(line => ({
                name: name(line.name),
                type: "line",
                data: line.values,
                connectNulls: true,
                symbol: "circle",
                symbolSize: 9,
                triggerLineEvent: true,
                lineStyle: {width: 2, cap: "round", join: "round"},
                itemStyle: {color: LINE_COLORS[line.name] || "#8A8F98", borderColor: "#FFFFFF", borderWidth: 1.5},
                emphasis: {focus: "series"},
            })) : [],
        }, [text.month, ...data.trend.map(line => name(line.name))],
        filled ? months.map((item, index) => [item, ...data.trend.map(line => valueFormat(line.values[index]))]) : [],
        event => {
            const line = data.trend[event.seriesIndex].name;
            const drawn = data.trend.map(item => item.name);
            pick("keyword", line === "Others" && drawn.length > 1
                ? boxes("keyword").map(box => box.value).filter(value => value === "Others" || !drawn.includes(value))
                : [line]);
        });
    }

    function donut(id, rows, colors, filter) {
        const total = rows.reduce((sum, row) => sum + row.jobs, 0);
        const share = row => percent(Math.round(row.jobs * 1000 / total) / 10);
        draw(id, {
            title: {
                text: total ? number(total) : text.empty, subtext: total ? text.jobs : "",
                left: total ? "29%" : "center", top: total ? "39%" : "middle", textAlign: total ? "center" : "auto",
                itemGap: 2,
                textStyle: {color: total ? INK : MUTED, fontSize: total ? 24 : 13.5, fontWeight: total ? 700 : 400},
                subtextStyle: {color: MUTED, fontSize: 12.5},
            },
            tooltip: tooltip({
                trigger: "item",
                valueFormatter: value => `${number(value)} (${percent(Math.round(value * 1000 / total) / 10)})`,
            }),
            legend: {
                orient: "vertical", left: "60%", top: "middle", icon: "circle", itemWidth: 9, itemHeight: 9, itemGap: 13,
                selectedMode: false,
                formatter: label => {
                    const row = rows.find(item => name(item.name) === label);
                    return `{name|${label}}{share|${share(row)}}`;
                },
                textStyle: {
                    color: INK, fontSize: 13,
                    rich: {name: {width: 76, color: INK, fontSize: 13}, share: {color: MUTED, fontSize: 13}},
                },
            },
            series: [{
                type: "pie",
                showEmptyCircle: false,
                center: ["30%", "50%"],
                radius: ["56%", "84%"],
                label: {show: false},
                itemStyle: {borderColor: "#FFFFFF", borderWidth: 2},
                data: rows.map(row => ({name: name(row.name), value: row.jobs, itemStyle: {color: colors[row.name] || "#8A8F98"}})),
            }],
        }, ["", text.jobs, text.share], rows.map(row => [name(row.name), number(row.jobs), share(row)]),
        event => pick(filter, [rows[event.dataIndex].name]),
        total ? {
            title: {left: "24%"},
            legend: {left: "53%"},
            series: [{center: ["25%", "50%"], radius: ["40%", "61%"]}],
        } : {});
    }

    function bars(id, rows, filter, {key = "jobs", format = number, extra = null, tip = format} = {}) {
        draw(id, {
            grid: grid({right: 56, top: 4, bottom: 4}),
            tooltip: tooltip({
                trigger: "item",
                valueFormatter: (value, index) => extra
                    ? `${tip(value)} (${number(rows[index][extra])} ${text.jobs.toLowerCase()})`
                    : tip(value),
            }),
            xAxis: valueAxis({show: false}),
            yAxis: nameAxis(rows.map(row => name(row.name)), {
                inverse: true, axisLine: {show: false}, axisLabel: {color: INK, fontSize: 12.5},
            }),
            series: [{
                type: "bar",
                data: rows.map(row => row[key]),
                barMaxWidth: 22,
                itemStyle: {color: BLUE, borderRadius: [0, 4, 4, 0]},
                label: {show: true, position: "right", color: INK, fontSize: 12.5, formatter: item => format(item.value)},
            }],
        }, ["", ...(extra ? [text.median, text.jobs] : [text.jobs])],
        rows.map(row => [name(row.name), format(row[key]), ...(extra ? [number(row[extra])] : [])]),
        event => pick(filter, rows[event.dataIndex].values || [rows[event.dataIndex].name]));
    }

    /* A short list with a bar behind each number. */
    function list(id, rows, filter) {
        const most = Math.max(...rows.map(row => row.jobs), 1);
        table(root.querySelector(`[data-chart="${id}"]`), ["", text.jobs, ""], rows.map(row => {
            let label = name(row.name);
            if (filter) {
                const button = cell("button", label);
                button.type = "button";
                button.className = "dash-pick";
                button.addEventListener("click", () => pick(filter, [row.name]));
                label = button;
            }
            const bar = document.createElement("span");
            bar.className = "dash-bar";
            bar.style.width = `${row.jobs * 100 / most}%`;
            const barCell = cell("td", bar);
            barCell.className = "dash-bar-cell";
            return [label, number(row.jobs), barCell];
        }));
    }

    function setCard(id, value, sub) {
        root.querySelector(`[data-card="${id}"]`).replaceChildren(...[value].flat());
        const note = root.querySelector(`[data-sub="${id}"]`);
        if (note && sub !== undefined) note.replaceChildren(...[sub].flat());
    }

    function change(card, note, format) {
        if (card.change === null) return "\u00a0";
        const element = cell("span", `${card.change > 0 ? "▲ +" : card.change < 0 ? "▼ " : ""}${percent(card.change)}`);
        if (card.change) element.className = card.change > 0 ? "is-up" : "is-down";
        return [element, ` ${note} (${format(card.before)})`];
    }

    function drawOverview(data) {
        document.getElementById("dashPeriod").textContent =
            fill(text.overviewPeriod, {month: month(data.month, "long"), day: day(data.last_date)});
        root.querySelectorAll("#panel-overview [data-note]").forEach(element => {
            element.textContent = fill(element.dataset.note, {month: month(data.month)});
        });
        const {cards} = data;
        const before = {month: month(data.months[data.months.length - 2])};
        const vsMonth = fill(text.vsMonth, before);
        setCard("jobs", number(cards.jobs.value),
            change(cards.jobs, data.month_is_over ? vsMonth : fill(text.vsDays, before), number));
        setCard("min_salary", salary(cards.min_salary.value), change(cards.min_salary, vsMonth, money));
        setCard("max_salary", salary(cards.max_salary.value), change(cards.max_salary, vsMonth, money));
        const years = cards.experience && [...new Set(cards.experience)].join("–");
        setCard("experience", years ? `${years} ${text.years}` : "–");

        lines("jobTrend", data, number, number);
        donut("seniority", data.seniority, LEVEL_COLORS, "seniority");
        donut("workType", data.work_type, WORK_COLORS, "work_type");
        bars("industry", data.industry, "industry");
        bars("education", data.education, "education");
        list("city", data.city, "city");
    }

    function drawSalary(data) {
        const from = form.elements.from.value;
        const to = form.elements.to.value;
        document.getElementById("dashPeriod").textContent = from
            ? fill(text.salaryRange, {from: day(from), to: day(to || data.last_date)})
            : fill(text.salaryPeriod, {day: day(to || data.last_date)});
        const {cards} = data;
        setCard("median_salary", salary(cards.median_salary));
        setCard("coverage", percent(cards.coverage),
            `${number(cards.disclosed)} ${fill(text.ofJobs, {total: number(cards.jobs)})}`);
        setCard("skills_per_job", number(cards.skills_per_job));
        setCard("top_skill", cards.top_skill || "–",
            data.skills.length ? fill(text.inJobs, {total: number(data.skills[0].jobs)}) : "\u00a0");

        lines("salaryTrend", data, value => millions(value, 0), money);

        const {buckets} = data;
        const counted = buckets.some(bucket => bucket.jobs);
        draw("buckets", {
            grid: grid({top: 28}),
            tooltip: tooltip({
                trigger: "item",
                valueFormatter: (value, index) => `${number(value)} (${percent(buckets[index].pct)})`,
            }),
            xAxis: nameAxis(counted ? buckets.map(bucket => range(bucket.label)) : [], {
                axisLabel: {color: MUTED, fontSize: 12, interval: 0, hideOverlap: false},
            }),
            yAxis: valueAxis({show: counted}),
            series: [{
                type: "bar",
                data: counted ? buckets.map(bucket => bucket.jobs) : [],
                barMaxWidth: 24,
                itemStyle: {color: BLUE, borderRadius: [4, 4, 0, 0]},
                label: {show: true, position: "top", color: INK, fontSize: 12.5, formatter: item => number(item.value)},
            }],
        }, ["", text.jobs, text.share],
        counted ? buckets.map(bucket => [range(bucket.label), number(bucket.jobs), percent(bucket.pct)]) : [],
        null, {xAxis: {axisLabel: {rotate: 45}}});

        bars("industrySalary", data.industry, "industry", {
            key: "salary", format: value => millions(value), extra: "jobs",
            tip: value => `${money(value)} ${text.salaryUnit}`,
        });

        const {seniority} = data;
        draw("distribution", {
            grid: grid(),
            tooltip: tooltip({
                trigger: "item",
                formatter: item => {
                    const row = seniority[item.seriesType === "boxplot" ? item.dataIndex : item.value[0]];
                    const head = echarts.format.encodeHTML(name(row.name));
                    if (item.seriesType !== "boxplot") return `${head}<br><b>${money(item.value[1])} ${text.salaryUnit}</b>`;
                    return [`${head} (${number(row.jobs)} ${text.jobs.toLowerCase()}), ${text.salaryUnit}`,
                        ...[[text.high, 4], [text.threeQuarters, 3], [text.median, 2], [text.quarter, 1], [text.low, 0]]
                            .map(([label, index]) => `${label}: <b>${money(row.box[index])}</b>`)].join("<br>");
                },
            }),
            xAxis: nameAxis(seniority.map(row => name(row.name))),
            yAxis: valueAxis({show: seniority.length > 0, axisLabel: {color: MUTED, fontSize: 12, formatter: value => millions(value, 0)}}),
            series: [{
                type: "boxplot",
                data: seniority.map(row => row.box),
                boxWidth: [12, 44],
                itemStyle: {color: "#CCE3FD", borderColor: "#1B64BE", borderWidth: 1.5},
            }, {
                type: "scatter",
                data: seniority.flatMap((row, index) => row.outliers.map(value => [index, value])),
                symbolSize: 8,
                itemStyle: {color: BLUE, opacity: 0.45},
            }],
        }, ["", text.jobs, text.low, text.quarter, text.median, text.threeQuarters, text.high],
        seniority.map(row => [name(row.name), number(row.jobs), ...row.box.map(money)]),
        event => pick("seniority", [seniority[event.seriesType === "boxplot" ? event.dataIndex : event.value[0]].name]));

        list("skills", data.skills);
        table(root.querySelector('[data-chart="proficiency"]'), [text.skillGroup, ...levels],
            data.proficiency.map(row => [row.name, ...row.levels.map(value => {
                const level = cell("td", value.toLocaleString(locale, {minimumFractionDigits: 1}));
                level.style.backgroundColor = `rgba(37, 125, 224, ${(value / 100 * 0.6).toFixed(3)})`;
                return level;
            })]));
    }

    /* ---------- Loading ---------- */

    async function load() {
        showFilters();
        const query = queryString();
        history.replaceState(null, "", query.size ? `?${query}` : location.pathname);
        if (request) request.abort();
        const current = request = new AbortController();
        root.classList.add("is-loading");
        try {
            const response = await fetch(`${root.dataset.url}?${query}`, {signal: current.signal});
            if (!response.ok) throw new Error(response.status);
            const data = await response.json();
            (tab === "salary" ? drawSalary : drawOverview)(data);
            message.hidden = true;
        } catch (error) {
            if (error.name === "AbortError") return;
            console.error(error);
            message.textContent = text.error;
            message.hidden = false;
        }
        if (request === current) root.classList.remove("is-loading");
    }

    /* ---------- Events ---------- */

    tabs.forEach((button, index) => {
        button.addEventListener("click", () => { showTab(button.dataset.tab); load(); });
        button.addEventListener("keydown", event => {
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
            const next = tabs[(index + 1) % tabs.length];
            next.focus();
            next.click();
        });
    });

    form.addEventListener("submit", event => event.preventDefault());
    form.addEventListener("change", load);
    monthFilter.addEventListener("click", event => {
        if (event.target.matches("input") && event.detail) monthFilter.open = false;
    });
    clearButton.addEventListener("click", () => {
        form.querySelectorAll("input[type=checkbox]").forEach(box => { box.checked = false; });
        chooseMonth("");
        form.elements.from.value = form.elements.to.value = "";
        load();
    });
    fields.forEach(button => button.addEventListener("click", () => openCalendar(button.dataset.field)));
    calendar.querySelectorAll("[data-step]").forEach(button => button.addEventListener("click", () => {
        const start = asDate(page);
        page = isoDay(new Date(start.getFullYear(), start.getMonth() + Number(button.dataset.step), 1));
        showDates();
    }));
    dayGrid.addEventListener("click", event => {
        if (event.target.dataset.day) chooseDay(event.target.dataset.day);
    });
    dayGrid.addEventListener("keydown", event => {
        const step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7}[event.key];
        if (!step || !event.target.dataset.day) return;
        event.preventDefault();
        const next = asDate(event.target.dataset.day);
        next.setDate(next.getDate() + step);
        focusDay(isoDay(next));
    });
    dateFilter.addEventListener("toggle", () => {
        if (!dateFilter.open && side) openCalendar(null);
    });
    presets.forEach(button => button.addEventListener("click", () => {
        form.elements.from.value = button.dataset.days ? daysAgo(Number(button.dataset.days)) : "";
        form.elements.to.value = "";
        dateFilter.open = false;
        load();
    }));

    /* On a narrow screen a menu moves to the left instead of going past the edge. */
    form.querySelectorAll(".dash-filter").forEach(filter => filter.addEventListener("toggle", () => {
        const menu = filter.querySelector(".dash-menu");
        menu.style.left = "";
        if (!filter.open) return;
        const past = menu.getBoundingClientRect().right - (document.documentElement.clientWidth - 16);
        if (past > 0) menu.style.left = `${-past}px`;
    }));

    /* Only one filter menu is open at a time, and a click elsewhere or Escape closes it. */
    const closeMenus = except => form.querySelectorAll("details[open]").forEach(menu => {
        if (menu !== except) menu.open = false;
    });
    document.addEventListener("click", event => closeMenus(  // the path still holds a day that was redrawn
        event.composedPath().find(item => item instanceof Element && item.matches(".dash-filter"))));
    document.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        const open = form.querySelector("details[open]");
        if (open) open.querySelector("summary").focus();
        closeMenus();
    });

    root.querySelectorAll(".dash-toggle").forEach(button => button.addEventListener("click", () => {
        const card = button.closest(".dash-card");
        const asTable = button.getAttribute("aria-pressed") !== "true";
        button.setAttribute("aria-pressed", asTable);
        button.textContent = asTable ? text.showChart : text.showTable;
        card.querySelector(".dash-plot").hidden = asTable;
        card.querySelector(".dash-table").hidden = !asTable;
    }));

    readAddress();
    /* ECharts measures the text it draws, so wait for the web font (but not for long). */
    Promise.race([
        document.fonts.load(`13px ${FONT}`),
        new Promise(resolve => { setTimeout(resolve, 1500); }),
    ]).finally(load);
})();
