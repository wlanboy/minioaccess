"use strict";

// Läuft synchron im <head>, bevor die Seite gezeichnet wird, damit kein falsches
// Theme aufblitzt. Ohne gespeicherte Wahl gilt prefers-color-scheme (CSS).
// Der Umschalter steht in app.js.
try {
    const theme = localStorage.getItem("theme");
    if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
    // localStorage gesperrt (z. B. Datenschutzeinstellungen): Systemvorgabe nutzen.
}
