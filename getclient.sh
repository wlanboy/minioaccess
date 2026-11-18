#!/bin/sh
# Lädt den MinIO-Client (mc) für lokale Entwicklung nach ./mc und prüft die Prüfsumme.
# Quelle ist der gepflegte Fork pgsty/mc (minio/mc ist archiviert). Der Fork liefert tar.gz-Archive
# mit dem Binary "mcli", das hier als ./mc landet.
# Version und Linux-Prüfsummen kommen aus mc-version.env (wie im Dockerfile).
set -eu

cd "$(dirname "$0")"

# MC_VERSION und MC_ARCHIVE_VERSION aus der Umgebung haben Vorrang vor mc-version.env
override_version="${MC_VERSION:-}"
override_archive="${MC_ARCHIVE_VERSION:-}"
. ./mc-version.env
pinned_version="$MC_VERSION"
MC_VERSION="${override_version:-$pinned_version}"
if [ "$MC_VERSION" != "$pinned_version" ] && [ -z "$override_archive" ]; then
  echo "Bei abweichender MC_VERSION auch MC_ARCHIVE_VERSION setzen (z. B. 20261112000000.0.0)" >&2
  exit 1
fi
MC_ARCHIVE_VERSION="${override_archive:-$MC_ARCHIVE_VERSION}"

case "$(uname -s)" in
  Linux) os=linux ;;
  Darwin) os=darwin ;;
  *) echo "Nicht unterstütztes Betriebssystem: $(uname -s)" >&2; exit 1 ;;
esac

case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "Nicht unterstützte Architektur: $(uname -m)" >&2; exit 1 ;;
esac

base="https://github.com/pgsty/mc/releases/download/${MC_VERSION}"
archive="mcli_${MC_ARCHIVE_VERSION}_${os}_${arch}.tar.gz"

# Linux-Prüfsummen der gepinnten Version aus mc-version.env, sonst aus der checksums.txt des Releases
sha256=""
if [ "$MC_VERSION" = "$pinned_version" ]; then
  case "$os-$arch" in
    linux-amd64) sha256="$MC_SHA256_LINUX_AMD64" ;;
    linux-arm64) sha256="$MC_SHA256_LINUX_ARM64" ;;
  esac
fi
if [ -z "$sha256" ]; then
  sha256=$(curl -fsSL "${base}/mcli_${MC_ARCHIVE_VERSION}_checksums.txt" | awk -v f="$archive" '$2 == f { print $1 }')
  if [ -z "$sha256" ]; then
    echo "Keine Prüfsumme für $archive gefunden" >&2
    exit 1
  fi
fi

echo "Lade mc ${MC_VERSION} (${os}-${arch}) von pgsty/mc"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/$archive" "${base}/${archive}"

if command -v sha256sum >/dev/null 2>&1; then
  actual=$(sha256sum "$tmp/$archive" | cut -d' ' -f1)
else
  actual=$(shasum -a 256 "$tmp/$archive" | cut -d' ' -f1)
fi
if [ "$actual" != "$sha256" ]; then
  echo "Prüfsumme falsch: erwartet $sha256, erhalten $actual" >&2
  exit 1
fi

tar -xzf "$tmp/$archive" -C "$tmp" mcli
chmod +x "$tmp/mcli"
mv "$tmp/mcli" mc
./mc --version | head -1
