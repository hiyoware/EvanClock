#!/usr/bin/env sh
set -eu

# --- Configura estos valores cuando la cuenta/repositorio existan ---
GITHUB_USER="USUARIO_GITHUB"
GITHUB_REPO="evanclock"
VERSION="latest" # o un tag como v1.0.0
# --------------------------------------------------------------------

APP="evanclock"
INSTALL_DIR="${HOME}/.local/bin"
INSTALL_PATH="${INSTALL_DIR}/${APP}"

if [ "$(uname -s)" != "Linux" ]; then
  echo "Error: este instalador soporta solo Linux." >&2
  exit 1
fi
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) ASSET="evanclock-linux-x86_64" ;;
  *) echo "Error: arquitectura no soportada: $ARCH (solo Linux x86-64)." >&2; exit 1 ;;
esac

if [ "$VERSION" = "latest" ]; then
  BASE_URL="https://github.com/${GITHUB_USER}/${GITHUB_REPO}/releases/latest/download"
else
  BASE_URL="https://github.com/${GITHUB_USER}/${GITHUB_REPO}/releases/download/${VERSION}"
fi

TMPDIR="$(mktemp -d)"
cleanup() { rm -rf "$TMPDIR"; }
trap cleanup EXIT INT TERM

need_cmd() { command -v "$1" >/dev/null 2>&1; }
if need_cmd curl; then
  DL="curl -fL --retry 3 -o"
elif need_cmd wget; then
  DL="wget -O"
else
  echo "Error: se necesita curl o wget." >&2
  exit 1
fi

echo "Descargando ${APP} desde ${BASE_URL}..."
$DL "$TMPDIR/$ASSET" "$BASE_URL/$ASSET"
$DL "$TMPDIR/$ASSET.sha256" "$BASE_URL/$ASSET.sha256"

echo "Verificando SHA256..."
EXPECTED="$(awk '{print $1}' < "$TMPDIR/$ASSET.sha256" | head -n 1)"
if need_cmd sha256sum; then
  ACTUAL="$(sha256sum "$TMPDIR/$ASSET" | awk '{print $1}')"
elif need_cmd shasum; then
  ACTUAL="$(shasum -a 256 "$TMPDIR/$ASSET" | awk '{print $1}')"
else
  echo "Error: se necesita sha256sum o shasum para verificar." >&2
  exit 1
fi
if [ -z "$EXPECTED" ] || [ "$EXPECTED" != "$ACTUAL" ]; then
  echo "Error: la verificación SHA256 falló." >&2
  echo "  esperado: $EXPECTED" >&2
  echo "  actual:   $ACTUAL" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"
install -m 0755 "$TMPDIR/$ASSET" "$INSTALL_PATH"

echo "Instalado en: $INSTALL_PATH"
case ":$PATH:" in
  *":$INSTALL_DIR:"*) ;;
  *) echo "Aviso: $INSTALL_DIR no está en PATH. Agrega: export PATH=\"$INSTALL_DIR:\$PATH\"" ;;
esac
echo "Ejecuta: $APP"
