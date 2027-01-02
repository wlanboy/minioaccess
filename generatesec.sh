#!/bin/sh
# Legt .secenv mit Benutzer und bcrypt-Hash für die optionale Basic Auth an.
# Aufruf: ./generatesec.sh [benutzer]
# Das Passwort wird abgefragt und nur über stdin weitergereicht, nicht als Argument.
# Für den Hash nimmt das Skript htpasswd (apache2-utils), sonst uv mit bcrypt, sonst Docker.
# Danach den Dienst neu starten, siehe NEUSTART.
set -eu

# Anpassen: Präfix der Variablen und Befehl, der die Werte übernimmt
PREFIX=MINIOACCESS
NEUSTART="docker compose up -d --force-recreate"

cd "$(dirname "$0")"
out=.secenv

user="${1:-}"
if [ -z "$user" ]; then
    printf 'Benutzer: '
    read -r user
fi
case "$user" in
    '' | *:*)
        echo "Benutzer darf nicht leer sein und keinen Doppelpunkt enthalten" >&2
        exit 1
        ;;
esac

# Passwort ohne Echo lesen.
stty_alt=$(stty -g)
trap 'stty "$stty_alt"' EXIT INT TERM
stty -echo
printf 'Passwort: '
IFS= read -r pass1
printf '\nPasswort wiederholen: '
IFS= read -r pass2
printf '\n'
stty "$stty_alt"
trap - EXIT INT TERM

if [ -z "$pass1" ]; then
    echo "Passwort darf nicht leer sein" >&2
    exit 1
fi
if [ "$pass1" != "$pass2" ]; then
    echo "Passwörter stimmen nicht überein" >&2
    exit 1
fi

if command -v htpasswd >/dev/null 2>&1; then
    hash=$(printf '%s' "$pass1" | htpasswd -niBC 12 "$user" | cut -d: -f2-)
elif command -v uv >/dev/null 2>&1; then
    hash=$(printf '%s' "$pass1" | uv run --quiet --no-project --with bcrypt python -I -c \
        'import sys, bcrypt; print(bcrypt.hashpw(sys.stdin.buffer.read(), bcrypt.gensalt(12)).decode())')
elif command -v docker >/dev/null 2>&1; then
    hash=$(printf '%s' "$pass1" | docker run --rm -i httpd:2.4-alpine htpasswd -niBC 12 "$user" | cut -d: -f2-)
else
    echo "Weder htpasswd noch uv noch docker gefunden" >&2
    exit 1
fi

# shellcheck disable=SC2016  # $ sind hier Literale des Hash-Präfixes
case "$hash" in
    '$2'?'$'*) ;;
    *)
        echo "Hash konnte nicht erzeugt werden" >&2
        exit 1
        ;;
esac

if [ -e "$out" ]; then
    printf '%s existiert schon. Überschreiben? [j/N] ' "$out"
    read -r antwort
    case "$antwort" in
        j | J) ;;
        *)
            echo "Abgebrochen"
            exit 1
            ;;
    esac
fi

umask 077
cat > "$out" <<EOF
# Basic Auth, erzeugt mit generatesec.sh. Werte ohne Anführungszeichen (format: raw).
${PREFIX}_AUTH_USER=$user
${PREFIX}_AUTH_HASH=$hash
EOF

echo "$out geschrieben. Übernehmen mit: $NEUSTART"
