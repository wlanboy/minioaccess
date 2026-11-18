"use strict";

// ---------------------------------------------------------------------------
// DOM-Helfer
// ---------------------------------------------------------------------------

/** Erzeugt ein Element. Texte werden immer als Textknoten eingefügt (kein innerHTML). */
function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs ?? {})) {
        if (value == null || value === false) continue;
        if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
        else if (key === "class") el.className = value;
        else el.setAttribute(key, value === true ? "" : value);
    }
    el.append(...children.flat(Infinity).filter((c) => c != null && c !== false));
    return el;
}

const ICONS = {
    plus: '<path d="M12 5v14M5 12h14"/>',
    trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6"/>',
    key: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6M15.5 7.5l3 3L22 7l-3-3"/>',
    power: '<path d="M12 2v10M18.36 6.64a9 9 0 1 1-12.73 0"/>',
    search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/>',
    bucket: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/>',
    shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    arrowLeft: '<path d="M19 12H5M12 19l-7-7 7-7"/>',
    chevron: '<path d="m9 18 6-6-6-6"/>',
    unlink: '<path d="M18.84 12.25 20.6 10.5a5 5 0 0 0-7.07-7.07l-1.77 1.76M5.17 11.75 3.4 13.5a5 5 0 0 0 7.07 7.07l1.76-1.76M8 2v3M2 8h3M16 22v-3M22 16h-3"/>',
    dice: '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.2" fill="currentColor"/><circle cx="15.5" cy="15.5" r="1.2" fill="currentColor"/><circle cx="15.5" cy="8.5" r="1.2" fill="currentColor"/><circle cx="8.5" cy="15.5" r="1.2" fill="currentColor"/>',
    eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36L21 8M21 3v5h-5"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    alert: '<circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
    moon: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
    monitor: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
};

/** Nur feste SVG-Strings aus ICONS landen in innerHTML. */
function icon(name) {
    const span = h("span", { class: "icon", "aria-hidden": "true" });
    span.innerHTML = `<svg viewBox="0 0 24 24">${ICONS[name]}</svg>`;
    return span;
}

/**
 * Button. `key` (data-key) identifiziert ihn über ein Neurendern hinweg,
 * damit render() den Fokus nach einer Aktion wieder auf ihn setzen kann.
 */
function button(label, { variant = "", iconName, onclick, type = "button", title, key } = {}) {
    return h("button", { type, class: `btn ${variant}`.trim(), onclick, title, "aria-label": title, "data-key": key },
        iconName && icon(iconName), label && h("span", null, label));
}

/** Sperrt den Button während einer Aktion und zeigt einen Spinner. */
async function busy(btn, fn) {
    btn.disabled = true;
    btn.classList.add("loading");
    try {
        return await fn();
    } finally {
        btn.disabled = false;
        btn.classList.remove("loading");
    }
}

// ---------------------------------------------------------------------------
// Formatierung
// ---------------------------------------------------------------------------

const POLICY_TYPES = [
    { value: "readonly", label: "Lesen", hint: "GetObject, ListBucket" },
    { value: "readwrite", label: "Lesen & Schreiben", hint: "s3:*" },
    { value: "writeonly", label: "Schreiben", hint: "PutObject, Multipart" },
];

const BUCKET_POLICY_RE = new RegExp(`^(.+)-(${POLICY_TYPES.map((t) => t.value).join("|")})$`);

/** Zerlegt eine von der App angelegte Policy `<bucket>-<typ>`, sonst null. */
function parseBucketPolicy(policy) {
    const m = BUCKET_POLICY_RE.exec(policy);
    return m ? { bucket: m[1], type: m[2] } : null;
}

function typeLabel(type) {
    return POLICY_TYPES.find((t) => t.value === type)?.label ?? type;
}

function formatDate(iso, withTime = false) {
    const date = iso ? new Date(iso) : null;
    if (!date || Number.isNaN(date.getTime())) return null;
    return date.toLocaleString("de-DE", {
        day: "2-digit", month: "2-digit", year: "numeric",
        ...(withTime && { hour: "2-digit", minute: "2-digit" }),
    });
}

function formatBytes(bytes) {
    if (bytes == null) return "–";
    const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
    let value = bytes;
    let i = 0;
    while (value >= 1024 && i < units.length - 1) {
        value /= 1024;
        i++;
    }
    return `${value.toLocaleString("de-DE", { maximumFractionDigits: i ? 1 : 0 })} ${units[i]}`;
}

function plural(n, one, many) {
    return `${n} ${n === 1 ? one : many}`;
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

const enc = encodeURIComponent;

async function api(method, path, body) {
    const headers = { "X-Requested-With": "minioaccess" }; // CSRF-Schutz, siehe main.py
    if (body) headers["Content-Type"] = "application/json";
    const res = await fetch(`/api${path}`, {
        method,
        headers,
        credentials: "same-origin",
        body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => null);
    if (!res.ok) {
        let detail = data?.detail ?? `${res.status} ${res.statusText}`;
        if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join(", ");
        throw new Error(detail);
    }
    return data;
}

/**
 * Führt eine schreibende Aktion aus, zeigt das Ergebnis als Toast und lädt die Ansicht neu.
 * Danach bekommt das Element mit data-key `focus` den Fokus (Standard: der auslösende Button).
 */
async function mutate(btn, method, path, body, { focus = btn.dataset.key } = {}) {
    try {
        const data = await busy(btn, () => api(method, path, body));
        toast(data.message, data.warning ? "warning" : "success");
        await render({ keepCache: true, focusKey: focus });
        return true;
    } catch (err) {
        toast(err.message, "error");
        return false;
    }
}

// ---------------------------------------------------------------------------
// Zustand pro Route (Suche, Filter), bleibt beim Neurendern erhalten
// ---------------------------------------------------------------------------

const routeStates = new Map();

function viewState() {
    const key = location.hash || "#/users";
    if (!routeStates.has(key)) routeStates.set(key, { query: "", filter: "" });
    return routeStates.get(key);
}

/** Größe und Objektanzahl (`mc du`) sind teuer. render() leert den Cache außer nach Aktionen. */
const usageCache = new Map();

function bucketDetail(bucket) {
    if (!usageCache.has(bucket)) {
        usageCache.set(bucket, api("GET", `/buckets/${enc(bucket)}`).catch((err) => {
            usageCache.delete(bucket);
            throw err;
        }));
    }
    return usageCache.get(bucket);
}

// ---------------------------------------------------------------------------
// Toasts & Dialog
// ---------------------------------------------------------------------------

/**
 * Erfolgsmeldungen gehen in den role="status"-Container (höflich angesagt),
 * Fehler und Warnungen in den role="alert"-Container (sofort angesagt).
 */
function toast(message, type = "info") {
    const el = h("div", { class: `toast toast-${type}` },
        icon(type === "success" ? "check" : "alert"), h("span", null, message));
    const urgent = type === "error" || type === "warning";
    document.getElementById(urgent ? "alerts" : "toasts").append(el);
    const remove = () => {
        el.classList.add("leaving");
        el.addEventListener("animationend", () => el.remove(), { once: true });
    };
    el.addEventListener("click", remove);
    setTimeout(remove, type === "success" ? 4000 : 8000);
}

/**
 * Zeigt `form` im modalen Dialog. Ergibt `resultFn()`, wenn mit dem Button
 * value="ok" abgeschickt wurde, sonst `null` (Abbrechen, Escape).
 *
 * Der Abbrechen-Button ist kein Submit-Button: Sonst wäre er der erste im
 * Formular und Enter in einem Eingabefeld würde den Dialog abbrechen statt
 * bestätigen. Beim Schließen setzt der Browser den Fokus zurück auf das
 * Element, das den Dialog geöffnet hat.
 */
function showDialog(form, resultFn, initialFocus) {
    const dialog = document.getElementById("dialog");
    dialog.replaceChildren(form);
    return new Promise((resolve) => {
        dialog.addEventListener("close", () => {
            resolve(dialog.returnValue === "ok" ? resultFn() : null);
        }, { once: true });
        dialog.returnValue = "";
        dialog.showModal();
        (initialFocus ?? form.querySelector(".btn-ghost")).focus();
    });
}

function dialogActions(okButton) {
    const dialog = document.getElementById("dialog");
    return h("div", { class: "dialog-actions" },
        h("button", { type: "button", class: "btn btn-ghost", onclick: () => dialog.close("cancel") }, "Abbrechen"),
        okButton);
}

/**
 * Modaler Dialog. Mit `input` wird ein Eingabefeld angezeigt und dessen Wert zurückgegeben,
 * sonst `true`. `list` zeigt zusätzlich eine Aufzählung unter dem Text. Abbruch ergibt `null`.
 */
function openDialog({ title, text, list, confirmLabel = "Bestätigen", danger = false, input }) {
    const field = input && h("input", {
        type: input.type ?? "text",
        placeholder: input.placeholder,
        minlength: input.minlength,
        required: true,
        autocomplete: "new-password",
    });

    const form = h("form", { method: "dialog" },
        h("h3", null, title),
        text && h("p", null, text),
        list?.length > 0 && h("ul", { class: "dialog-list" }, list.map((item) => h("li", { class: "mono" }, item))),
        field && passwordField(field),
        dialogActions(h("button", { value: "ok", class: `btn ${danger ? "btn-danger" : "btn-primary"}` }, confirmLabel)),
    );
    return showDialog(form, () => (field ? field.value : true), field);
}

/**
 * Rückfrage vor dem Löschen eines Buckets. Standard: nur leere Buckets (mc rb).
 * Mit Häkchen wird der Inhalt mitgelöscht (rb --force); dann muss der Name
 * eingetippt werden. `grants` ist die Zahl der Berechtigungen auf dem Bucket,
 * die beim Löschen mit entfernt werden (null = unbekannt).
 * Ergibt `{ force }` oder bei Abbruch `null`.
 */
function confirmBucketDelete(bucket, grants) {
    const force = h("input", { type: "checkbox" });
    const nameField = h("input", { placeholder: bucket, autocomplete: "off", spellcheck: "false" });
    const nameRow = h("label", { class: "dialog-field", hidden: true },
        h("span", null, "Zur Bestätigung den Bucket-Namen eingeben:"), nameField);
    const ok = h("button", { value: "ok", class: "btn btn-danger" }, "Löschen");

    const update = () => {
        nameRow.hidden = !force.checked;
        ok.disabled = force.checked && nameField.value !== bucket;
    };
    force.addEventListener("change", () => { update(); if (force.checked) nameField.focus(); });
    nameField.addEventListener("input", update);

    const form = h("form", { method: "dialog" },
        h("h3", null, "Bucket löschen?"),
        h("p", null, `„${bucket}“ wird nur gelöscht, wenn er leer ist.`),
        h("p", null, grants === null
            ? "Die Berechtigungen auf diesen Bucket werden mit entfernt."
            : grants === 0
                ? "Auf diesen Bucket sind keine Berechtigungen vergeben."
                : `${plural(grants, "Berechtigung", "Berechtigungen")} auf diesen Bucket ${grants === 1 ? "wird" : "werden"} mit entfernt.`),
        h("label", { class: "dialog-check" }, force,
            h("span", null, "Inhalt mitlöschen (alle Objekte, nicht rückgängig zu machen)")),
        nameRow,
        dialogActions(ok),
    );
    return showDialog(form, () => ({ force: force.checked }));
}

// ---------------------------------------------------------------------------
// Bausteine
// ---------------------------------------------------------------------------

function pageHeader(title, subtitle, ...actions) {
    return h("header", { class: "page-header" },
        h("div", null, h("h1", null, title), subtitle && h("p", { class: "muted" }, subtitle)),
        h("div", { class: "page-actions" }, actions,
            button("", { variant: "btn-ghost btn-icon", iconName: "refresh", title: "Neu laden", onclick: () => render() })),
    );
}

function card(title, ...children) {
    return h("section", { class: "card" }, title && h("h2", { class: "card-title" }, title), children);
}

function emptyState(iconName, text) {
    return h("div", { class: "empty" }, icon(iconName), h("p", null, text));
}

function badge(text, variant) {
    return h("span", { class: `badge badge-${variant}` }, text);
}

function chips(values, className, max = Infinity) {
    if (!values?.length) return h("span", { class: "muted" }, "–");
    const shown = values.slice(0, max);
    const rest = values.length - shown.length;
    return h("div", { class: "chips" },
        shown.map((v) => h("span", { class: `chip ${className}` }, v)),
        rest > 0 && h("span", { class: "chip chip-more", title: values.slice(max).join(", ") }, `+${rest}`));
}

/** Suchfeld, das seinen Wert im Zustand der Route hält. `onInput` filtert neu. */
function searchInput(placeholder, onInput) {
    const state = viewState();
    return h("label", { class: "search" }, icon("search"),
        h("input", {
            type: "search", placeholder, value: state.query, "aria-label": placeholder, "data-key": "search",
            oninput: (e) => { state.query = e.target.value; onInput(); },
        }));
}

function currentQuery() {
    return viewState().query.trim().toLowerCase();
}

/** Passwortfeld mit Anzeigen- und Generieren-Button. */
function passwordField(input) {
    const toggle = button("", {
        variant: "btn-ghost btn-icon", iconName: "eye", title: "Anzeigen",
        onclick: () => { input.type = input.type === "password" ? "text" : "password"; },
    });
    const generate = button("", {
        variant: "btn-ghost btn-icon", iconName: "dice", title: "Zufälliges Passwort erzeugen",
        onclick: () => { input.value = randomSecret(); input.type = "text"; input.focus(); },
    });
    return h("div", { class: "input-group" }, input, toggle, generate);
}

function randomSecret(length = 24) {
    const chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
    const bytes = crypto.getRandomValues(new Uint32Array(length));
    return Array.from(bytes, (b) => chars[b % chars.length]).join("");
}

/**
 * Button, der unter der Tabellenzeile `tr` eine Detailzeile auf- und zuklappt.
 * `load()` liefert deren Inhalt (Promise) und wird bei jedem Aufklappen aufgerufen.
 */
function expandToggle(tr, colspan, label, load) {
    let detail = null;
    const btn = button("", { variant: "btn-ghost btn-icon btn-expand", iconName: "chevron", title: label });
    btn.setAttribute("aria-expanded", "false");
    btn.addEventListener("click", async () => {
        if (detail?.isConnected) {
            detail.remove();
            btn.setAttribute("aria-expanded", "false");
            return;
        }
        const cell = h("td", { colspan }, h("p", { class: "muted" }, "Lade …"));
        detail = h("tr", { class: "detail-row" }, cell);
        tr.after(detail);
        btn.setAttribute("aria-expanded", "true");
        try {
            cell.replaceChildren(await load());
        } catch (err) {
            cell.replaceChildren(h("p", { class: "muted" }, err.message));
        }
    });
    return btn;
}

/**
 * Tabelle mit Suchfeld. `columns`: [{ label, render(row), class }].
 * `match(row)` liefert den durchsuchbaren Text einer Zeile.
 * `filter`: optionale Auswahlliste neben der Suche, { label, options: [{ value, label, test(row) }] }.
 * `expand`: optional { label, load(row) }, macht Zeilen aufklappbar.
 * Suchbegriff und Filter stehen im Zustand der Route und überleben ein Neurendern.
 */
function dataTable({ title, columns, rows, empty, emptyIcon, match, filter, expand }) {
    const state = viewState();
    const colspan = columns.length + (expand ? 1 : 0);
    const tbody = h("tbody");

    const renderRow = (row) => {
        const tr = h("tr");
        if (expand) {
            tr.append(h("td", { class: "expand" }, expandToggle(tr, colspan, expand.label, () => expand.load(row))));
        }
        tr.append(...columns.map((c) => h("td", { class: c.class, "data-label": c.label }, c.render(row))));
        return tr;
    };

    const fill = () => {
        const query = currentQuery();
        const test = filter?.options.find((o) => o.value === state.filter)?.test;
        const visible = rows.filter((r) =>
            (!query || match(r).toLowerCase().includes(query)) && (!test || test(r)));
        tbody.replaceChildren(...visible.map(renderRow));
        if (!visible.length) {
            tbody.append(h("tr", null, h("td", { colspan, class: "no-match" }, "Keine Treffer.")));
        }
    };
    fill();

    const filterSelect = filter && h("select", {
        "aria-label": filter.label, "data-key": "filter",
        onchange: (e) => { state.filter = e.target.value; fill(); },
    }, filter.options.map((o) => h("option", { value: o.value, selected: o.value === state.filter }, o.label)));

    const head = h("div", { class: "card-head" },
        h("h2", { class: "card-title" }, title, h("span", { class: "count" }, rows.length)),
        rows.length > 0 && h("div", { class: "card-tools" }, filterSelect, searchInput("Suchen …", fill)));

    if (!rows.length) return h("section", { class: "card" }, head, emptyState(emptyIcon, empty));

    return h("section", { class: "card" }, head,
        h("div", { class: "table-wrap" },
            h("table", null,
                h("thead", null, h("tr", null,
                    expand && h("th", { class: "expand" }, h("span", { class: "sr-only" }, "Details")),
                    columns.map((c) => h("th", { class: c.class }, c.label)))),
                tbody)));
}

function skeleton() {
    return h("div", { class: "skeleton-wrap" },
        h("div", { class: "skeleton skeleton-title" }),
        h("div", { class: "skeleton skeleton-card" }),
        h("div", { class: "skeleton skeleton-card tall" }));
}

// ---------------------------------------------------------------------------
// Ansichten
// ---------------------------------------------------------------------------

/** Policies eines Users als Chips. Bucket-Policies verlinken auf die Bucket-Seite. */
function userPolicyChips(policies, bucketNames) {
    if (!policies?.length) return h("span", { class: "muted" }, "–");
    return h("div", { class: "chips" }, policies.map((policy) => {
        const parsed = parseBucketPolicy(policy);
        if (parsed && bucketNames.has(parsed.bucket)) {
            return h("a", { href: `#/bucket/${enc(parsed.bucket)}`, class: "chip chip-link", title: `Policy ${policy}` },
                `${parsed.bucket} · ${typeLabel(parsed.type)}`);
        }
        return h("span", { class: "chip" }, policy);
    }));
}

const USER_FILTER = {
    label: "Status-Filter",
    options: [
        { value: "", label: "Alle" },
        { value: "enabled", label: "Nur aktive", test: (u) => u.enabled },
        { value: "disabled", label: "Nur deaktivierte", test: (u) => !u.enabled },
    ],
};

async function usersView() {
    const [users, buckets] = await Promise.all([
        api("GET", "/users"),
        api("GET", "/buckets").catch(() => []), // nur für die Links, die Seite geht auch ohne
    ]);
    const bucketNames = new Set(buckets.map((b) => b.name));
    const active = users.filter((u) => u.enabled).length;

    const name = h("input", {
        name: "access_key", placeholder: "Benutzername", required: true, autocomplete: "off", "data-key": "user-name",
    });
    const secret = h("input", {
        name: "secret_key", type: "password", placeholder: "Passwort (min. 12 Zeichen)",
        required: true, minlength: 12, autocomplete: "new-password",
    });
    const submit = button("Erstellen", { variant: "btn-primary", iconName: "plus", type: "submit" });
    const form = h("form", {
        class: "inline-form",
        onsubmit: async (e) => {
            e.preventDefault();
            await mutate(submit, "POST", "/users", { access_key: name.value, secret_key: secret.value },
                { focus: "user-name" });
        },
    }, name, passwordField(secret), submit);

    return [
        pageHeader("Benutzer", `${users.length} Benutzer · ${active} aktiv`),
        card("Neuer Benutzer", form),
        dataTable({
            title: "Vorhandene Benutzer",
            rows: users,
            empty: "Noch keine Benutzer angelegt.",
            emptyIcon: "key",
            match: (u) => [u.name, ...(u.policies ?? [])].join(" "),
            filter: USER_FILTER,
            columns: [
                { label: "Name", render: (u) => h("span", { class: "mono strong" }, u.name) },
                {
                    label: "Status",
                    render: (u) => u.enabled ? badge("aktiv", "success") : badge("deaktiviert", "warning"),
                },
                { label: "Berechtigungen", render: (u) => userPolicyChips(u.policies, bucketNames) },
                {
                    label: "", class: "actions",
                    render: (u) => {
                        const path = `/users/${enc(u.name)}`;
                        const key = `user:${u.name}`;
                        const toggle = button(u.enabled ? "Deaktivieren" : "Aktivieren", {
                            variant: "btn-ghost", iconName: "power", key: `${key}:toggle`,
                            onclick: () => mutate(toggle, "POST", `${path}/${u.enabled ? "disable" : "enable"}`),
                        });
                        const pw = button("", {
                            variant: "btn-ghost btn-icon", iconName: "key", title: "Passwort ändern", key: `${key}:pw`,
                            onclick: async () => {
                                const value = await openDialog({
                                    title: "Passwort ändern",
                                    text: `Neues Passwort für „${u.name}“.`,
                                    confirmLabel: "Speichern",
                                    input: { type: "password", placeholder: "Neues Passwort (min. 12 Zeichen)", minlength: 12 },
                                });
                                if (value) await mutate(pw, "PUT", `${path}/password`, { secret_key: value });
                            },
                        });
                        const del = button("", {
                            variant: "btn-ghost btn-icon danger", iconName: "trash", title: "Löschen", key: `${key}:del`,
                            onclick: async () => {
                                const ok = await openDialog({
                                    title: "Benutzer löschen?",
                                    text: `„${u.name}“ wird endgültig entfernt.`,
                                    confirmLabel: "Löschen", danger: true,
                                });
                                if (ok) await mutate(del, "DELETE", path, undefined, { focus: "search" });
                            },
                        });
                        return [toggle, pw, del];
                    },
                },
            ],
        }),
    ];
}

async function bucketsView() {
    const buckets = await api("GET", "/buckets");

    const name = h("input", {
        name: "name", placeholder: "bucket-name", required: true, autocomplete: "off", "data-key": "bucket-name",
        pattern: "[a-z0-9][a-z0-9.\\-]{1,61}[a-z0-9]",
        title: "3–63 Zeichen: Kleinbuchstaben, Ziffern, Punkt und Bindestrich",
    });
    const submit = button("Erstellen", { variant: "btn-primary", iconName: "plus", type: "submit" });
    const form = h("form", {
        class: "inline-form",
        onsubmit: async (e) => {
            e.preventDefault();
            await mutate(submit, "POST", "/buckets", { name: name.value }, { focus: "bucket-name" });
        },
    }, name, submit);

    const grid = h("div", { class: "bucket-grid" });
    const fill = () => {
        const query = currentQuery();
        const visible = buckets.filter((b) => !query || b.name.toLowerCase().includes(query));
        grid.replaceChildren(...visible.map(({ name: b, created }) => {
            const del = button("", {
                variant: "btn-ghost btn-icon danger", iconName: "trash", title: `Bucket ${b} löschen`,
                onclick: async (e) => {
                    e.preventDefault();
                    const grants = await api("GET", `/buckets/${enc(b)}/policies`)
                        .then((list) => list.length, () => null);
                    const choice = await confirmBucketDelete(b, grants);
                    if (choice) {
                        const query = choice.force ? "?force=true" : "";
                        await mutate(del, "DELETE", `/buckets/${enc(b)}${query}`, undefined, { focus: "search" });
                    }
                },
            });
            const date = formatDate(created);
            return h("div", { class: "bucket-tile" },
                h("a", { href: `#/bucket/${enc(b)}`, class: "bucket-link" },
                    h("span", { class: "bucket-icon" }, icon("bucket")),
                    h("span", { class: "bucket-text" },
                        h("span", { class: "bucket-name mono" }, b),
                        date && h("span", { class: "bucket-date", title: formatDate(created, true) }, `erstellt ${date}`)),
                    icon("chevron")),
                del);
        }));
        if (!visible.length) grid.append(h("p", { class: "no-match" }, "Keine Treffer."));
    };
    fill();

    return [
        pageHeader("Buckets", `${buckets.length} Buckets`),
        card("Neuer Bucket", form),
        h("section", { class: "card" },
            h("div", { class: "card-head" },
                h("h2", { class: "card-title" }, "Vorhandene Buckets", h("span", { class: "count" }, buckets.length)),
                buckets.length > 0 && searchInput("Suchen …", fill)),
            buckets.length ? grid : emptyState("bucket", "Noch keine Buckets vorhanden.")),
    ];
}

/** Erstellungsdatum, Größe und Objektanzahl. Lädt nach, damit die Seite nicht auf `mc du` wartet. */
function bucketStats(bucket) {
    const value = () => h("span", { class: "stat-value" }, "…");
    const created = value();
    const size = value();
    const objects = value();
    const note = h("p", { class: "muted", hidden: true });
    const stat = (label, el) => h("div", { class: "stat" }, h("span", { class: "label" }, label), el);

    bucketDetail(bucket).then((d) => {
        created.textContent = formatDate(d.created, true) ?? "–";
        size.textContent = formatBytes(d.size);
        objects.textContent = (d.objects ?? 0).toLocaleString("de-DE");
    }, (err) => {
        for (const el of [created, size, objects]) el.textContent = "–";
        note.textContent = err.message;
        note.hidden = false;
    });

    return card("Übersicht",
        h("div", { class: "stats" }, stat("Erstellt", created), stat("Größe", size), stat("Objekte", objects)),
        note);
}

async function bucketView(bucket) {
    const [policies, users] = await Promise.all([
        api("GET", `/buckets/${enc(bucket)}/policies`),
        api("GET", "/users"),
    ]);
    const typeOf = (policy) => policy.slice(bucket.length + 1);
    const bucketPath = `/buckets/${enc(bucket)}/policies`;

    // Aktuelle Zugriffsarten pro User (mehrere nur bei Altlasten von vor 2.1)
    const access = new Map();
    for (const p of policies) access.set(p.user, [...(access.get(p.user) ?? []), typeOf(p.policy)]);

    const userSelect = h("select", { name: "user", required: true },
        h("option", { value: "", disabled: true, selected: true }, "Benutzer wählen …"),
        users.map((u) => h("option", { value: u.name },
            access.has(u.name) ? `${u.name} (${access.get(u.name).map(typeLabel).join(", ")})` : u.name)));

    const segmented = h("div", { class: "segmented", role: "radiogroup", "aria-label": "Zugriff" },
        POLICY_TYPES.map((t, i) => h("label", null,
            h("input", { type: "radio", name: "policy_type", value: t.value, checked: i === 0 }),
            h("span", null, h("strong", null, t.label), h("small", null, t.hint)))));

    const submit = button("Berechtigung setzen", { variant: "btn-primary", iconName: "plus", type: "submit" });
    const submitLabel = submit.lastChild;

    // Hat der gewählte User schon Zugriff, dessen Art vorwählen: Der Button ersetzt sie dann.
    userSelect.addEventListener("change", () => {
        const current = access.get(userSelect.value);
        submitLabel.textContent = current ? "Zugriff ändern" : "Berechtigung setzen";
        if (current) {
            const radio = segmented.querySelector(`input[value="${CSS.escape(current[0])}"]`);
            if (radio) radio.checked = true;
        }
    });

    const form = h("form", {
        class: "stack-form",
        onsubmit: async (e) => {
            e.preventDefault();
            const policyType = new FormData(form).get("policy_type");
            await mutate(submit, "POST", bucketPath, { user: userSelect.value, policy_type: policyType });
        },
    },
    h("div", { class: "field" }, h("span", { class: "label" }, "Benutzer"), userSelect),
    h("div", { class: "field" }, h("span", { class: "label" }, "Zugriff"), segmented),
    h("div", null, submit));

    /** Zugriffsart direkt in der Zeile ändern (ersetzt die bisherige Policy, siehe set_bucket_access). */
    const accessSelect = (p) => {
        const type = typeOf(p.policy);
        const select = h("select", {
            class: "access-select", "aria-label": `Zugriff für ${p.user}`, "data-key": `access:${p.user}:${p.policy}`,
            onchange: async () => {
                const ok = await mutate(select, "POST", bucketPath, { user: p.user, policy_type: select.value },
                    { focus: `access:${p.user}:${bucket}-${select.value}` });
                if (!ok) select.value = type;
            },
        }, POLICY_TYPES.map((t) => h("option", { value: t.value, selected: t.value === type }, t.label)));
        return h("span", { class: "policy-cell" }, select, h("span", { class: "mono muted" }, p.policy));
    };

    return [
        h("a", { href: "#/buckets", class: "back" }, icon("arrowLeft"), "Buckets"),
        pageHeader(bucket, "Bucket-Berechtigungen"),
        bucketStats(bucket),
        dataTable({
            title: "Aktuelle Berechtigungen",
            rows: policies,
            empty: "Für diesen Bucket sind keine Berechtigungen vergeben.",
            emptyIcon: "shield",
            match: (p) => `${p.user} ${p.policy}`,
            columns: [
                { label: "Benutzer", render: (p) => h("span", { class: "mono strong" }, p.user) },
                { label: "Zugriff", render: accessSelect },
                {
                    label: "", class: "actions",
                    render: (p) => {
                        const btn = button("Entfernen", {
                            variant: "btn-ghost danger", iconName: "unlink",
                            onclick: async () => {
                                const ok = await openDialog({
                                    title: "Berechtigung entfernen?",
                                    text: `Policy „${p.policy}“ wird von „${p.user}“ gelöst.`,
                                    confirmLabel: "Entfernen", danger: true,
                                });
                                if (ok) {
                                    await mutate(btn, "DELETE", `${bucketPath}/${enc(p.policy)}/users/${enc(p.user)}`,
                                        undefined, { focus: "search" });
                                }
                            },
                        });
                        return btn;
                    },
                },
            ],
        }),
        card("Neue Berechtigung",
            users.length ? form : emptyState("key", "Lege zuerst einen Benutzer an.")),
    ];
}

async function policiesView() {
    const policies = await api("GET", "/policies");

    const documents = new Map();
    const loadDocument = (name) => {
        if (!documents.has(name)) {
            documents.set(name, api("GET", `/policies/${enc(name)}`).then(
                (p) => h("pre", { class: "json" }, JSON.stringify(p.document, null, 2)),
                (err) => { documents.delete(name); throw err; }));
        }
        // Der <pre> darf nur an einer Stelle hängen, deshalb eine Kopie.
        return documents.get(name).then((pre) => pre.cloneNode(true));
    };

    return [
        pageHeader("Policies", `${policies.length} Policies`),
        dataTable({
            title: "Alle Policies",
            rows: policies,
            empty: "Keine Policies gefunden.",
            emptyIcon: "shield",
            match: (p) => [p.name, ...p.actions, ...p.resources, ...(p.users ?? [])].join(" "),
            expand: { label: "JSON-Dokument anzeigen", load: (p) => loadDocument(p.name) },
            columns: [
                {
                    label: "Name",
                    render: (p) => h("span", { class: "policy-cell" },
                        h("span", { class: "mono strong" }, p.name),
                        p.builtin && badge("System", "neutral")),
                },
                { label: "Benutzer", render: (p) => chips(p.users, "", 3) },
                { label: "Actions", render: (p) => chips(p.actions, "chip-action") },
                { label: "Resources", render: (p) => chips(p.resources, "chip-resource") },
                {
                    label: "", class: "actions",
                    render: (p) => {
                        if (p.builtin) return null;
                        const users = p.users ?? [];
                        const del = button("", {
                            variant: "btn-ghost btn-icon danger", iconName: "trash", title: "Löschen",
                            onclick: async () => {
                                const ok = await openDialog({
                                    title: "Policy löschen?",
                                    text: users.length
                                        ? `„${p.name}“ ist ${plural(users.length, "Benutzer", "Benutzern")} zugeordnet. `
                                          + "Diese Zuordnungen werden vor dem Löschen gelöst:"
                                        : `„${p.name}“ wird entfernt.`,
                                    list: users,
                                    confirmLabel: users.length ? "Lösen und löschen" : "Löschen",
                                    danger: true,
                                });
                                if (!ok) return;
                                const query = users.length ? "?detach=true" : "";
                                await mutate(del, "DELETE", `/policies/${enc(p.name)}${query}`, undefined,
                                    { focus: "search" });
                            },
                        });
                        return del;
                    },
                },
            ],
        }),
    ];
}

// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------

const THEMES = [
    { value: "system", label: "System", icon: "monitor" },
    { value: "light", label: "Hell", icon: "sun" },
    { value: "dark", label: "Dunkel", icon: "moon" },
];

function currentTheme() {
    return THEMES.find((t) => t.value === document.documentElement.dataset.theme) ?? THEMES[0];
}

/** Gespeicherte Wahl in localStorage, „System“ löscht sie (dann gilt prefers-color-scheme). */
function setTheme(value) {
    const root = document.documentElement;
    if (value === "system") delete root.dataset.theme;
    else root.dataset.theme = value;
    try {
        if (value === "system") localStorage.removeItem("theme");
        else localStorage.setItem("theme", value);
    } catch {
        // localStorage gesperrt: Wahl gilt nur bis zum Neuladen.
    }
    updateThemeToggle();
}

function updateThemeToggle() {
    const btn = document.getElementById("theme-toggle");
    const current = currentTheme();
    const next = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
    btn.replaceChildren(icon(current.icon), h("span", null, `Design: ${current.label}`));
    btn.setAttribute("aria-label", `Design: ${current.label}. Wechseln zu ${next.label}`);
    btn.title = `Wechseln zu ${next.label}`;
}

function initThemeToggle() {
    const btn = document.getElementById("theme-toggle");
    btn.addEventListener("click", () => {
        const current = currentTheme();
        setTheme(THEMES[(THEMES.indexOf(current) + 1) % THEMES.length].value);
    });
    updateThemeToggle();
}

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------

function parseRoute() {
    const [, section = "users", ...rest] = location.hash.replace(/^#/, "").split("/");
    const param = rest.length ? decodeURIComponent(rest.join("/")) : null;
    switch (section) {
        case "buckets": return { nav: "buckets", view: bucketsView };
        case "bucket": return param ? { nav: "buckets", view: () => bucketView(param) } : { nav: "buckets", view: bucketsView };
        case "policies": return { nav: "policies", view: policiesView };
        default: return { nav: "users", view: usersView };
    }
}

let renderToken = 0;

/**
 * Baut die Ansicht der aktuellen Route. Nach einer Aktion (`keepCache`) bleiben
 * Scrollposition und `mc du`-Ergebnisse erhalten, und `focusKey` bestimmt, welches
 * Element (data-key) den Fokus bekommt. Suchbegriff und Filter hält viewState().
 */
async function render({ keepCache = false, focusKey } = {}) {
    const token = ++renderToken;
    const route = parseRoute();
    const main = document.getElementById("view");
    if (!keepCache) usageCache.clear();

    for (const link of document.querySelectorAll(".nav a")) {
        link.classList.toggle("active", link.dataset.route === route.nav);
    }

    // Skelett nur beim Seitenwechsel, nicht beim Neuladen nach einer Aktion
    const sameRoute = main.dataset.route === location.hash;
    const scrollY = window.scrollY;
    if (!sameRoute) {
        main.dataset.route = location.hash;
        main.replaceChildren(skeleton());
        window.scrollTo(0, 0);
    }

    try {
        const content = await route.view();
        if (token !== renderToken) return;
        main.replaceChildren(...content);
    } catch (err) {
        if (token !== renderToken) return;
        main.replaceChildren(h("div", { class: "card error-card" },
            icon("alert"),
            h("div", null, h("h2", null, "Laden fehlgeschlagen"), h("p", { class: "muted" }, err.message)),
            button("Erneut versuchen", { variant: "btn-primary", iconName: "refresh", onclick: () => render() })));
    }

    if (sameRoute) window.scrollTo(0, scrollY);
    if (focusKey) main.querySelector(`[data-key="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
}

window.addEventListener("hashchange", () => render());
initThemeToggle();
render();
