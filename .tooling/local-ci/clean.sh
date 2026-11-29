#!/usr/bin/env bash
# =============================================================================
# personal-template / per-layer clean driver
# =============================================================================
# Removes build artefacts / caches / dist outputs per language layer. Hard-coded
# delete lists (= no globs that can escape repo root), plus the repository's own
# paths in .tooling/repo/clean-paths.txt (one path from the root per line,
# literal, removed by `all`; a path that leaves the repository is refused and
# nothing is removed). Failures are loud; the `set -euo pipefail` +
# `shopt -s nullglob` combo ensures missing dirs do not accidentally pass empty
# paths to `rm -rf`.
#
# Usage:
#   task clean LAYER=python|node|docs|all
#   # or directly:
#   bash .tooling/local-ci/clean.sh <layer>
#
# Exit:
#   0 = success (or layer skipped because nothing existed)
#   1 = unknown layer
# =============================================================================

set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${SCRIPT_DIR}" in
    */_core/.tooling/local-ci) PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)" ;;
    *)                         PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"   ;;
esac
cd "${PROJECT_ROOT}"

# shellcheck source=setup-lib.sh
source "${SCRIPT_DIR}/setup-lib.sh"

LAYER="${1:-${LAYER:-}}"
if [ -z "${LAYER}" ]; then
    log_fail "usage: clean.sh <layer>  where layer ∈ python|node|docs|all"
    exit 1
fi

# Remove a path (file or dir). No-op on missing.
clean_path() {
    local p
    for p in "$@"; do
        if [ -e "${p}" ] || [ -L "${p}" ]; then
            rm -rf -- "${p}"
            log_ok "removed ${p}"
        fi
    done
}

clean_python() {
    log_info "cleaning python layer"
    clean_path __pycache__ .pytest_cache .mypy_cache .ruff_cache .coverage \
               htmlcov build dist *.egg-info src/*/__pycache__ \
               src/*/*/__pycache__ tests/__pycache__
    # Recursively delete __pycache__ (= they appear in arbitrary subdirs).
    find . -type d -name __pycache__ \
        -not -path './.venv/*' -not -path './venv/*' \
        -not -path './node_modules/*' -exec rm -rf {} + 2>/dev/null || true
    # Walking pyc files separately catches stray bytecode outside a __pycache__.
    find . -type f -name '*.pyc' \
        -not -path './.venv/*' -not -path './venv/*' \
        -not -path './node_modules/*' -delete 2>/dev/null || true
}

clean_node() {
    log_info "cleaning node layer"
    clean_path node_modules dist .next .vite .turbo .cache \
               frontend/node_modules frontend/dist frontend/.vite
}

clean_docs() {
    log_info "cleaning docs layer"
    clean_path docs/build docs/source/_build site _site
}

# The repository's own paths, one per line; `#` starts a comment.
EXTRA_LIST=".tooling/repo/clean-paths.txt"
extra_paths=()

# Read the list and refuse, before anything is removed, a path that is not plainly
# inside the repository: absolute, with `..`, `.` or `.git` parts, or reached
# through a link that leads outside.
read_extra_paths() {
    [ -f "${EXTRA_LIST}" ] || return 0
    local line parent root
    root="$(pwd -P)"
    while IFS= read -r line || [ -n "${line}" ]; do
        line="${line%%#*}"
        line="$(printf '%s' "${line}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
        line="${line%/}"
        [ -z "${line}" ] && continue
        case "/${line}/" in
            //*|*/./*|*/../*|*/.git/*)
                log_fail "${EXTRA_LIST}: not a path inside the repository: ${line}"
                return 1 ;;
        esac
        parent="$(dirname -- "${line}")"
        if [ -d "${parent}" ]; then
            case "$(cd -- "${parent}" && pwd -P)/" in
                "${root}/"*) ;;
                *)
                    log_fail "${EXTRA_LIST}: leads outside the repository: ${line}"
                    return 1 ;;
            esac
        fi
        extra_paths+=("${line}")
    done < "${EXTRA_LIST}"
}

case "${LAYER}" in
    python) clean_python ;;
    node)   clean_node ;;
    docs)   clean_docs ;;
    all)
        read_extra_paths
        clean_python
        clean_node
        clean_docs
        if [ "${#extra_paths[@]}" -gt 0 ]; then
            clean_path "${extra_paths[@]}"
        fi
        ;;
    *)
        log_fail "unknown layer: ${LAYER} (expected: python|node|docs|all)"
        exit 1
        ;;
esac

log_ok "clean.sh ${LAYER}: done"
