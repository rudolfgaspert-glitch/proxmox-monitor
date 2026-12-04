#!/usr/bin/env bash
# Build a GitHub release: proxmox-monitor-<version>.tar.gz plus a standalone
# bootstrap install.sh with the archive URL and sha256 baked in.
#
# The bootstrap copy lives outside the archive (embedding the archive's own
# hash inside a file in that archive is impossible). Upload both files as
# release assets; the one-command URL points at the install.sh asset.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MERGED="$(cd "$HERE/.." && pwd)"
VERSION="1.4.0"
OUT="$MERGED/dist"
SRC_ROOT=""
RAW_URL=""
REPO="rudolfgaspert-glitch/proxmox-monitor"

usage() {
    cat <<EOF
Usage: make-release.sh [options]

  --version X.Y.Z   release version (default 1.4.0)
  --out DIR         output directory (default ../dist)
  --repo OWNER/NAME GitHub repository (default rudolfgaspert-glitch/proxmox-monitor)
  --src DIR         source root with host/, nas/, webapp/ (default ../src)
  --raw-url URL     value for PM_INSTALL_RAW_URL in the bootstrap (cluster use)
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version) VERSION="${2:?}"; shift 2 ;;
        --out)     OUT="${2:?}"; shift 2 ;;
        --repo)    REPO="${2:?}"; shift 2 ;;
        --src)     SRC_ROOT="${2:?}"; shift 2 ;;
        --raw-url) RAW_URL="${2:?}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "bad version: $VERSION" >&2; exit 2; }
case "$OUT/" in
    "$HERE/"*) echo "output directory must be outside $HERE" >&2; exit 2 ;;
esac

if [[ -z "$SRC_ROOT" ]]; then
    SRC_ROOT="$MERGED/src"
fi

if [[ -f "$SRC_ROOT/webapp/core/app.py" && -d "$SRC_ROOT/webapp/sections/nas/" \
      && -f "$SRC_ROOT/host/hm_collect.py" && -f "$SRC_ROOT/host/hm_watchdog.py" \
      && -f "$SRC_ROOT/host/hm_snapshot.py" ]]; then
    # Flat layout: host/, nas/, webapp/ directly under the source root.
    SRC_WEBAPP="$SRC_ROOT/webapp"
    SRC_COLLECTOR="$SRC_ROOT/host/hm_collect.py"
    SRC_WATCHDOG="$SRC_ROOT/host/hm_watchdog.py"
    NAS_SRC_DIR="$SRC_ROOT/nas"
    echo "INFO: flat source layout under $SRC_ROOT" >&2
else
    # Legacy layouts: webapp/ or host-monitor/webapp, with nested host sources.
    SRC_WEBAPP="$SRC_ROOT/webapp"
    [[ -d "$SRC_WEBAPP" ]] || SRC_WEBAPP="$SRC_ROOT/host-monitor/webapp"
    if [[ ! -d "$SRC_WEBAPP" ]]; then
        echo "ERROR: no valid source layout under $SRC_ROOT (expected host/, nas/, webapp/)" >&2
        exit 1
    fi
    if [[ ! -f "$SRC_WEBAPP/core/app.py" ]] || [[ ! -d "$SRC_WEBAPP/sections/nas/" ]]; then
        echo "ERROR: $SRC_WEBAPP must contain core/app.py and sections/nas/" >&2
        exit 1
    fi
    HOST_SRC="$SRC_ROOT"

    # The legacy layout nests collector/watchdog/NAS sources under
    # host-monitor/ and nas-monitor/, or src/.
    _find_host_file() {
        local rel="$1"
        local p
        for p in "$HOST_SRC/$rel" \
                 "$HOST_SRC/host-monitor/$rel" \
                 "$HOST_SRC/host/$rel" \
                 "$HOST_SRC/src/host/$rel"; do
            [[ -f "$p" ]] && { printf '%s' "$p"; return 0; }
        done
        return 1
    }

    SRC_COLLECTOR="$(_find_host_file "host-collector/hm_collect.py")" \
        || { echo "collector not found under $HOST_SRC" >&2; exit 1; }
    SRC_WATCHDOG="$(_find_host_file "host-watchdog/hm_watchdog.py")" \
        || { echo "watchdog not found under $HOST_SRC" >&2; exit 1; }
    NAS_SRC_DIR=""
    for _d in "$HOST_SRC/nas-monitor/host" "$HOST_SRC/nas" "$HOST_SRC/src/nas"; do
        [[ -d "$_d" ]] && { NAS_SRC_DIR="$_d"; break; }
    done
fi

stage="$(mktemp -d "${TMPDIR:-/tmp}/pm-release.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
root="$stage/proxmox-monitor-$VERSION"
mkdir -p "$root/src/host" "$root/src/nas"
cp -a "$HERE" "$root/installer"
cp -a "$SRC_WEBAPP" "$root/src/webapp"
cp -a "$SRC_COLLECTOR" "$root/src/host/hm_collect.py"
SRC_SNAPSHOT="$(dirname "$SRC_COLLECTOR")/hm_snapshot.py"
[[ -f "$SRC_SNAPSHOT" ]] || { echo "hm_snapshot.py not found next to $SRC_COLLECTOR" >&2; exit 1; }
cp -a "$SRC_SNAPSHOT" "$root/src/host/hm_snapshot.py"
cp -a "$SRC_WATCHDOG" "$root/src/host/hm_watchdog.py"
if [[ -d "$NAS_SRC_DIR" ]]; then
    cp -a "$NAS_SRC_DIR/." "$root/src/nas/"
fi
find "$root" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$root" -type d -name .venv -prune -exec rm -rf {} +
find "$root" -type d -name .state -prune -exec rm -rf {} +
printf '%s\n' "$VERSION" > "$root/VERSION"

mkdir -p "$OUT"
archive="$OUT/proxmox-monitor-$VERSION.tar.gz"
# находка №12 (installer): повторная сборка той же версии переписывает архив с
# новой sha без сигнала. Предыдущий sha256 (если есть) сохраняем рядом и
# печатаем предупреждение — клиенты со старым именем увидят подмену байтов.
prev_sha_file="$OUT/proxmox-monitor-$VERSION.tar.gz.sha256.prev"
if [[ -f "$archive" ]]; then
    prev_sha="$(sha256sum "$archive" 2>/dev/null | awk '{print $1}')"
    [[ -n "$prev_sha" ]] && printf '%s\n' "$prev_sha" >"$prev_sha_file"
fi
# Владелец root и без записи для группы/всех: права исходного дерева (0666 из
# Windows-tar или контейнера с umask 0) в выпуск не попадают.
tar -C "$stage" --exclude='*.pyc' --owner=0 --group=0 --numeric-owner --mode='u=rwX,go=rX' \
    -czf "$archive" "proxmox-monitor-$VERSION"

# Verify the released archive itself (not only the source tree): the new web UI
# must be inside, otherwise the installer would ship the old one again.
listing="$(tar -tzf "$archive")"
for need in "src/webapp/core/app.py" "src/webapp/sections/nas/" "VERSION"; do
    if ! grep -q "/$need" <<<"$listing" && ! grep -qx "$need" <<<"$listing"; then
        echo "ERROR: release archive is missing $need" >&2
        exit 1
    fi
done

sha="$(sha256sum "$archive" | awk '{print $1}')"
if [[ -n "${prev_sha:-}" && "$prev_sha" != "$sha" ]]; then
    echo "WARNING: $VERSION archive was rebuilt; previous sha256 $prev_sha" >&2
    echo "WARNING: new sha256 $sha — clients with the old name fetch different bytes" >&2
fi
printf '%s\n' "$sha" >"$archive.sha256"

bootstrap="$OUT/install.sh"
release_url="https://github.com/$REPO/releases/download/v$VERSION/proxmox-monitor-$VERSION.tar.gz"
install_url="https://github.com/$REPO/releases/download/v$VERSION/install.sh"
[[ -n "$RAW_URL" ]] || RAW_URL="$install_url"
text="$(cat "$HERE/install.sh"; printf x)"
text="${text%x}"
olds=(
    'PM_VERSION="${PM_VERSION:-1.4.0}"'
    'PM_RELEASE_URL="${PM_RELEASE_URL:-}"'
    'PM_RELEASE_SHA256="${PM_RELEASE_SHA256:-}"'
    'PM_INSTALL_RAW_URL="${PM_INSTALL_RAW_URL:-}"'
)
news=(
    'PM_VERSION="${PM_VERSION:-'"$VERSION"'}"'
    'PM_RELEASE_URL="${PM_RELEASE_URL:-'"$release_url"'}"'
    'PM_RELEASE_SHA256="${PM_RELEASE_SHA256:-'"$sha"'}"'
    'PM_INSTALL_RAW_URL="${PM_INSTALL_RAW_URL:-'"$RAW_URL"'}"'
)
for i in "${!olds[@]}"; do
    old="${olds[$i]}"
    new="${news[$i]}"
    if [[ "$text" != *"$old"* ]]; then
        echo "bootstrap pattern not found: $old" >&2
        exit 1
    fi
    text="${text//"$old"/"$new"}"
done
printf '%s' "$text" > "$bootstrap"
chmod +x "$bootstrap"

printf 'archive:   %s\n' "$archive"
printf 'sha256:    %s\n' "$sha"
printf 'release notes: sha256 %s  %s\n' "$sha" "$(basename "$archive")"
printf 'bootstrap: %s\n' "$bootstrap"
printf '\nUpload both assets, then run:\n'
# shellcheck disable=SC2016  # the $(curl ...) is literal output for the user to copy; only %s is substituted
printf '  bash -c "$(curl -fsSL https://github.com/%s/releases/download/v%s/install.sh)"\n' \
    "$REPO" "$VERSION"
