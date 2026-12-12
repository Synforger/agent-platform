#!/usr/bin/env bash
# =============================================================================
# personal-template / aggregate security audit
# =============================================================================
# Runs every available security scanner against the working tree and aggregates
# exit codes. Each scanner section is skipped (with a warning, not a fail) when
# the corresponding tool is not on PATH or the stack is absent — keeps
# `task audit` workable with any mix of stacks.
#
# Scanners (= roughly in fastest-to-slowest order):
#   - anon-scan           full-tree personal-identifier scan
#   - gitleaks            full-history secret scan (= deeper than the pre-commit
#                         `gitleaks protect --staged` mode)
#   - pip-audit           python: PyPI advisory db check
#   - pnpm / npm audit    node: advisory db check
#
# Every dependency list git tracks is audited, at any depth (= audit_targets.py
# lists them): a folder with `uv.lock` runs pip-audit inside uv's environment, a
# folder with `pnpm-lock.yaml` runs `pnpm audit`, one with `package-lock.json`
# runs `npm audit` on the production deps. A list no scanner reads (a package.json
# with no lock, a Swift `Package.resolved`) is said to be "not checked", never
# counted as clean.
#
# With AUDIT_REPORT_DIR set, each section also leaves its output in that folder
# (`section-<n>.out`) and a line `<file> <status> <kind> <label>` in
# `report.tsv` (status: clean / findings / error / skipped / not-checked), for the startup
# check `dep_audit` (= startup/dep_audit_run.py) to count what was found.
#
# Usage:
#   task audit
#   # or directly:
#   bash .tooling/local-ci/audit.sh
#
# Exit:
#   0 = every available scanner clean (or skipped)
#   1 = at least one scanner reported findings
# =============================================================================

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${SCRIPT_DIR}" in
    */_core/.tooling/local-ci) PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)" ;;
    *)                         PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"   ;;
esac
cd "${PROJECT_ROOT}"

# shellcheck source=setup-lib.sh
source "${SCRIPT_DIR}/setup-lib.sh"

overall_fail=0

section_count=0

# report_section <status> <kind> <label> — one line of the report, when a report folder is asked for.
report_section() {
    [ -n "${AUDIT_REPORT_DIR:-}" ] || return 0
    printf 'section-%s.out\t%s\t%s\t%s\n' "${section_count}" "$1" "$2" "$3" >> "${AUDIT_REPORT_DIR}/report.tsv"
}

# run_kept <command...> — the command, with its output also kept in the report folder; its own exit code.
# It reads no input: a scanner that read the loop's own input below would eat the list of targets.
run_kept() {
    if [ -z "${AUDIT_REPORT_DIR:-}" ]; then
        "$@" < /dev/null
        return
    fi
    "$@" < /dev/null 2>&1 | tee "${AUDIT_REPORT_DIR}/section-${section_count}.out" >&2
    return "${PIPESTATUS[0]}"
}

# run_section <kind> <label> <command...>
run_section() {
    local kind="$1" label="$2"; shift 2
    local title="=== ${label} ==="
    section_count=$((section_count + 1))
    printf '\n%s\n' "${title}" >&2
    run_kept "$@"
    local code=$?
    if [ "${code}" -eq 0 ]; then
        log_ok "${label}: clean"
        report_section clean "${kind}" "${label}"
    elif [ "${kind}" = anon-scan ] && [ "${code}" -eq 2 ]; then
        # anon-scan exits 2 for a missing or broken word list: it did not look, so it found nothing to count
        log_fail "${label}: could not run (exit=${code})"
        report_section error "${kind}" "${label} (exit ${code}: word list missing or broken)"
        overall_fail=1
    else
        log_fail "${label}: findings (exit=${code})"
        report_section findings "${kind}" "${label}"
        overall_fail=1
    fi
}

# skip_section <kind> <label> <reason...> — a scanner that could not run: said as skipped, and in the report.
skip_section() {
    local kind="$1" label="$2"; shift 2
    local reason="$*"
    section_count=$((section_count + 1))
    printf '\n=== %s ===\n' "${label}" >&2
    log_warn "${label}: skipped (${reason})"
    report_section skipped "${kind}" "${label} (${reason})"
}

# not_checked_section <label> <reason...> — a dependency list no scanner reads: warned, never counted clean.
not_checked_section() {
    local label="$1"; shift
    local reason="$*"
    section_count=$((section_count + 1))
    printf '\n=== %s ===\n' "${label}" >&2
    log_warn "${label}: not checked (${reason})"
    report_section not-checked unscanned "${label} (${reason})"
}

# ---- anon-scan -------------------------------------------------------------

ANON_SCANNER="${SCRIPT_DIR}/anon-scan.sh"
if [ ! -x "${ANON_SCANNER}" ] && [ -f "${HOME}/.git-hooks/scanners/anon-scan.sh" ]; then
    ANON_SCANNER="${HOME}/.git-hooks/scanners/anon-scan.sh"
fi
if [ -f "${ANON_SCANNER}" ]; then
    run_section anon-scan "anon-scan" bash "${ANON_SCANNER}"
else
    skip_section anon-scan "anon-scan" "scanner not found (repo-local or guard-dispatcher)"
fi

# ---- gitleaks (full-history) -----------------------------------------------

if check_command gitleaks; then
    run_section gitleaks "gitleaks (full history)" gitleaks detect --no-banner --redact
else
    skip_section gitleaks "gitleaks" "not installed (brew install gitleaks | apt install gitleaks)"
fi

# ---- dependency lists (= every one git tracks, at any depth) -----------------

# One scanner for each line of audit_targets.py: `<kind> <folder> <reason>`.
while IFS=$'\t' read -r kind folder reason; do
    dir="${PROJECT_ROOT}/${folder}"
    case "${kind}" in
        uv)
            label="pip-audit (${folder}, uv)"
            if check_command uv; then
                run_section pip-audit "${label}" bash -c 'cd "$1" && uv run --with pip-audit pip-audit' _ "${dir}"
            else
                skip_section pip-audit "${label}" "uv not installed"
            fi ;;
        pip)
            if check_command pip-audit; then
                run_section pip-audit "pip-audit" pip-audit
            else
                skip_section pip-audit "pip-audit" "not installed (pip install pip-audit)"
            fi ;;
        pnpm)
            label="pnpm audit (${folder})"
            if check_command pnpm; then
                run_section pnpm-audit "${label}" bash -c 'cd "$1" && pnpm audit' _ "${dir}"
            else
                skip_section pnpm-audit "${label}" "pnpm not installed"
            fi ;;
        npm)
            label="npm audit (${folder})"
            if check_command npm; then
                run_section npm-audit "${label}" bash -c 'cd "$1" && npm audit --omit=dev' _ "${dir}"
            else
                skip_section npm-audit "${label}" "npm not installed"
            fi ;;
        unscanned)
            not_checked_section "${folder}" "${reason}" ;;
    esac
done < <(python3 "${SCRIPT_DIR}/audit_targets.py" "${PROJECT_ROOT}")

printf '\n' >&2
if [ "${overall_fail}" -eq 0 ]; then
    log_ok "audit: all available scanners clean"
    exit 0
fi
log_fail "audit: one or more scanners reported findings"
exit 1
