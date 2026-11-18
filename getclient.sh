#!/bin/sh
# Lädt den MinIO-Client (mc) für lokale Entwicklung nach ./mc und prüft die Prüfsumme.
# dl.min.io liefert mc nicht mehr aus (410 Gone), Quelle sind die GitHub-Releases.
# Version und Linux-Prüfsummen kommen aus mc-version.env (wie im Dockerfile).
set -eu

cd "$(dirname "$0")"

# MC_VERSION aus der Umgebung hat Vorrang vor mc-version.env
override_version="${MC_VERSION:-}"
. ./mc-version.env
pinned_version="$MC_VERSION"
MC_VERSION="${override_version:-$pinned_version}"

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

# Linux-Prüfsummen der gepinnten Version aus mc-version.env, sonst die veröffentlichte .sha256sum
sha256=""
if [ "$MC_VERSION" = "$pinned_version" ]; then
  case "$os-$arch" in
    linux-amd64) sha256="$MC_SHA256_LINUX_AMD64" ;;
    linux-arm64) sha256="$MC_SHA256_LINUX_ARM64" ;;
  esac
fi

url="https://github.com/minio/mc/releases/download/${MC_VERSION}/mc.${os}-${arch}.${MC_VERSION}"
if [ -z "$sha256" ]; then
  sha256=$(curl -fsSL "${url}.sha256sum" | cut -d' ' -f1)
fi

echo "Lade mc ${MC_VERSION} (${os}-${arch})"
curl -fsSL -o mc.tmp "$url"

if command -v sha256sum >/dev/null 2>&1; then
  actual=$(sha256sum mc.tmp | cut -d' ' -f1)
else
  actual=$(shasum -a 256 mc.tmp | cut -d' ' -f1)
fi
if [ "$actual" != "$sha256" ]; then
  rm -f mc.tmp
  echo "Prüfsumme falsch: erwartet $sha256, erhalten $actual" >&2
  exit 1
fi

chmod +x mc.tmp
mv mc.tmp mc
./mc --version | head -1
