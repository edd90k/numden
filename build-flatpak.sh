#!/usr/bin/env bash
# Build the NumDen Flatpak desktop edition: dist/NumDen-<version>-x86_64.flatpak
#
# This assembles the app directory directly and uses flatpak build-finish /
# build-export / build-bundle, so it does not require flatpak-builder or the
# GNOME SDK. It targets the installed org.gnome.Platform//50 runtime (which
# already provides Python 3, PyGObject, GTK3 and WebKitGTK).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ID="com.edd90k.NumDen"
BRANCH="stable"
RUNTIME_REF="org.gnome.Platform/x86_64/50"
WORK="${ROOT}/.flatpak-build"
APPDIR="${WORK}/appdir"
REPO="${WORK}/repo"
DIST="${ROOT}/dist"
PYTHON_BIN="${PYTHON_BIN:-python3}"

cd "$ROOT"

VERSION="$("$PYTHON_BIN" -c 'import sys; sys.path.insert(0, sys.argv[1]); from version import __version__; print(__version__)' "$ROOT")"
BUILD_DATE="$(date -u +%F)"
if [ -z "$VERSION" ]; then
  echo "Could not read version from version.py" >&2
  exit 1
fi
OUT="${DIST}/NumDen-${VERSION}-x86_64.flatpak"

echo "Checking runtime ${RUNTIME_REF}…"
if ! flatpak info "${RUNTIME_REF}" >/dev/null 2>&1; then
  echo "Runtime ${RUNTIME_REF} is not installed. Install it with:" >&2
  echo "  flatpak install flathub org.gnome.Platform//50" >&2
  exit 1
fi

rm -rf "$APPDIR" "$REPO"
mkdir -p \
  "$APPDIR/files/bin" \
  "$APPDIR/files/share/numden/site-packages" \
  "$APPDIR/files/share/applications" \
  "$APPDIR/files/share/icons/hicolor/256x256/apps" \
  "$APPDIR/files/share/metainfo" \
  "$DIST"

echo "Copying NumDen ${VERSION} files…"
SHARE="${APPDIR}/files/share/numden"
cp ./*.py requirements.txt "$SHARE/"
cp -r templates static "$SHARE/"
mkdir -p "${APPDIR}/files/share/doc/numden"
cp LICENSE NOTICE THIRD_PARTY_NOTICES.md "${APPDIR}/files/share/doc/numden/"
for module in ./*.py; do
  if [ ! -f "${SHARE}/$(basename "$module")" ]; then
    echo "Missing packaged Python module: $(basename "$module")" >&2
    exit 1
  fi
done
find "$SHARE" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$SHARE" -type f -name '*.pyc' -delete

echo "Installing Python dependencies (Flask, Gunicorn, pywebview)…"
"$PYTHON_BIN" -m pip install \
  --quiet --disable-pip-version-check --no-compile \
  --target "${SHARE}/site-packages" \
  -r requirements.txt "pywebview==6.2.1"
# Compiled speedups inside the pure-Python deps are optional; remove any
# architecture/version-specific .so files so the runtime's Python picks the
# portable Python fallbacks instead.
find "${SHARE}/site-packages" -type f -name '*.so' -delete
find "${SHARE}/site-packages" -type d -name '__pycache__' -prune -exec rm -rf {} +

cat > "${APPDIR}/files/bin/numden" <<'EOF'
#!/bin/sh
HERE=/app/share/numden
export PYTHONPATH="$HERE/site-packages:$HERE"
export PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 "$HERE/desktop_launcher.py" "$@"
EOF
chmod +x "${APPDIR}/files/bin/numden"

cp flatpak/com.edd90k.NumDen.desktop \
  "${APPDIR}/files/share/applications/com.edd90k.NumDen.desktop"
sed -e "s/@VERSION@/${VERSION}/g" -e "s/@DATE@/${BUILD_DATE}/g" \
  flatpak/com.edd90k.NumDen.metainfo.xml \
  > "${APPDIR}/files/share/metainfo/com.edd90k.NumDen.metainfo.xml"
cp flatpak/com.edd90k.NumDen.png \
  "${APPDIR}/files/share/icons/hicolor/256x256/apps/com.edd90k.NumDen.png"

cat > "${APPDIR}/metadata" <<EOF
[Application]
name=${APP_ID}
runtime=${RUNTIME_REF}
sdk=org.gnome.Sdk/x86_64/50
command=numden
EOF

echo "Finalising Flatpak metadata…"
flatpak build-finish \
  --command=numden \
  --share=network \
  --socket=wayland \
  --socket=fallback-x11 \
  --share=ipc \
  --device=dri \
  --talk-name=org.freedesktop.Flatpak \
  "$APPDIR"

echo "Exporting repository and bundle…"
flatpak build-export --disable-sandbox --subject="NumDen ${VERSION}" "$REPO" "$APPDIR" "$BRANCH"
flatpak build-bundle \
  --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo \
  "$REPO" "$OUT" "$APP_ID" "$BRANCH"

echo
echo "Built NumDen ${VERSION}: ${OUT}"
ls -lh "$OUT"
