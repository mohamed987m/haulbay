#!/usr/bin/env bash
# Haulbay verification gate.
#
# Runs the forbidden-pattern check, the compile check, the UI smoke test,
# the full test suite, the extension JS tests and the --doctor self-check.
# Prints PASS or FAIL for every step and a final summary; exits non-zero if
# any step fails. The steps and the profiles:
#
#   ./verify.sh --quiet           the full gate (tags, final runs)
#   ./verify.sh --quiet --slice   the same, but the public-export copy skips
#                                 its second full suite and count floor

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

QUIET=0
PROFILE=full
for arg in "$@"; do
  case "$arg" in
    --quiet) QUIET=1 ;;
    --slice) PROFILE=slice ;;
    *) echo "verify.sh: unknown argument: $arg (use --quiet and/or --slice)"; exit 2 ;;
  esac
done
# the export copy's inner run gets the profile from the outer one
INNER_SLICE=0
if [ "${HAULBAY_IN_PUBLIC_EXPORT_CHECK:-}" = "1" ] && [ "${HAULBAY_GATE_PROFILE:-}" = "slice" ]; then
  INNER_SLICE=1
  PROFILE=slice
fi

# One gate at a time on this machine: a second gate waits for
# the first instead of slowing both down and making timing tests flaky. The
# export copy's inner run and every verify.sh a test starts inherit the lock.
# flock -o: only the flock process holds the lock, never a test's leftover child.
if [ -z "${HAULBAY_GATE_LOCKED:-}" ] && command -v flock >/dev/null 2>&1; then
  GATE_LOCK="${HAULBAY_GATE_LOCK_FILE:-${TMPDIR:-/tmp}/haulbay-verify.lock}"
  export HAULBAY_GATE_LOCKED=1
  flock -n "$GATE_LOCK" true \
    || echo "Another gate is running on this machine; waiting for it to finish..."
  exec flock -o "$GATE_LOCK" bash "$ROOT/verify.sh" "$@"
fi

# UI tests run offscreen: this gate is meant for headless/CI machines too.
export QT_QPA_PLATFORM=offscreen   # always: no test window ever opens on the screen

if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="$(command -v python3)"
fi

PYFLAGS=""   # interpreter options of a unittest step (the full suite sets faulthandler)

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/haulbay-verify.XXXXXX")"
cleanup() { rm -rf "$TMP_DIR"; }
trap cleanup EXIT

RESULTS=()   # "<PASS|FAIL> <label>"

# every test step runs with throw-away home and XDG folders and no session
# bus, so a test that forgets its own sandbox can never reach the real home
# or the user's systemd; Python's user packages (quickjs) are
# still found where they are installed. The doctor (step f) reads the real home.
SANDBOX="$TMP_DIR/sandbox"
mkdir -p "$SANDBOX/home" "$SANDBOX/config" "$SANDBOX/state" "$SANDBOX/cache" \
  "$SANDBOX/data" "$SANDBOX/run"
chmod 700 "$SANDBOX/run"
USER_BASE="$("$PY" -m site --user-base 2>/dev/null || true)"
SANDBOX_ENV=(HOME="$SANDBOX/home" XDG_CONFIG_HOME="$SANDBOX/config"
  XDG_STATE_HOME="$SANDBOX/state" XDG_CACHE_HOME="$SANDBOX/cache"
  XDG_DATA_HOME="$SANDBOX/data" XDG_RUNTIME_DIR="$SANDBOX/run")
[ -n "$USER_BASE" ] && SANDBOX_ENV+=(PYTHONUSERBASE="$USER_BASE")

record() {  # <state> <label>
  RESULTS+=("$1 $2")
  printf '%-6s %s\n' "$1" "$2"
}

section() { [ "$QUIET" = "1" ] || printf '\n=== %s ===\n' "$*"; }

# how many tests a unittest run skipped (0 on a healthy machine)
skips_in() {
  grep -oE 'skipped=[0-9]+' "$1" 2>/dev/null | tail -1 | cut -d= -f2 || echo 0
}

# how many tests a unittest run executed (empty if it did not finish)
ran_in() {
  grep -E '^Ran [0-9]+ tests? in ' "$1" 2>/dev/null | tail -1 \
    | sed -E 's/^Ran ([0-9]+) tests? in .*/\1/'
}

# run a unittest step; a step with skipped tests is a FAIL
run_unittest() {  # <label> <log> <args...>   ($PYFLAGS: interpreter options)
  local label="$1" log="$2"
  shift 2
  local cmd
  # shellcheck disable=SC2206
  if [ "$1" = "--parallel-suite" ]; then   # every module, in parallel groups
    cmd=("$PY" tools/run_suite.py ${PYFLAGS:+--python-flag "$PYFLAGS"})
  else
    cmd=("$PY" $PYFLAGS -m unittest "$@")
  fi
  if env -u DBUS_SESSION_BUS_ADDRESS "${SANDBOX_ENV[@]}" "${cmd[@]}" >"$log" 2>&1; then
    :
  else
    tail -40 "$log"
    record FAIL "$label"
    return
  fi
  local skipped
  skipped="$(skips_in "$log")"
  : "${skipped:=0}"
  if [ "$skipped" != "0" ]; then
    grep -iE "skipped" "$log" | tail -10
    echo "  ^ $skipped test(s) were SKIPPED; every step must run everything."
    record FAIL "$label ($skipped skipped)"
  else
    local ran
    ran="$(ran_in "$log")"
    record PASS "$label"
    [ -n "$ran" ] && printf '  Ran %s tests\n' "$ran"
  fi
}

# ---------------------------------------------------------------- a. patterns
section "a. forbidden patterns"
bad=0
if out=$(grep -rnE '^[^#]*addButtons' app --include=*.py 2>/dev/null); then
  printf '%s\n' "$out"
  bad=1
fi
if out=$(grep -nE '^[^#]*pairs\[1\]' app/ui/dialogs.py 2>/dev/null); then
  printf '%s\n' "$out"
  bad=1
fi
[ "$bad" = "0" ] && record PASS "no forbidden patterns" \
                 || record FAIL "forbidden pattern found (addButtons / pairs[1])"

# ---------------------------------------------------------------- b. compile
section "b. compile"
if "$PY" -m compileall -q app >"$TMP_DIR/compile.log" 2>&1; then
  record PASS "python -m compileall app"
else
  cat "$TMP_DIR/compile.log"
  record FAIL "compileall app"
fi

# ---------------------------------------------------------------- b2. pyflakes
section "b2. pyflakes"
if "$PY" -c 'import pyflakes' >/dev/null 2>&1; then
  flakes_rc=0
  "$PY" -m pyflakes app tools >"$TMP_DIR/pyflakes.log" 2>&1 || flakes_rc=$?
  if [ "$flakes_rc" = "0" ] && [ ! -s "$TMP_DIR/pyflakes.log" ]; then
    record PASS "python -m pyflakes app tools"
  else
    cat "$TMP_DIR/pyflakes.log"
    record FAIL "pyflakes app tools"
  fi
else
  echo "pyflakes is not installed; the static check cannot run."
  echo "Fix: $PY -m pip install pyflakes   (or: pip install pyflakes)"
  record FAIL "pyflakes missing (pip install pyflakes)"
fi

# a module the full suite (step d) ran: PASS when the suite finished, the
# module was in one of its groups and no FAIL/ERROR line names it
# (steps c and e read this instead of running it again)
from_suite() {  # <label> <module>
  local label="$1" mod="$2" block
  # only the output of the module's own group (up to the next "=== " line):
  # another group's "Ran" line never stands in for a crashed one
  block="$(awk -v re="^=== group .*[)]: (.* )?$mod( |\$)" \
    '/^=== /{inblk = ($0 ~ re)} inblk' "$TMP_DIR/suite.log" 2>/dev/null)"
  if [ -z "$block" ]; then
    record FAIL "$label (not in the full suite)"
  elif ! printf '%s\n' "$block" | grep -qE '^Ran [0-9]+ tests? in '; then
    record FAIL "$label (its group of the full suite did not finish)"
  elif printf '%s\n' "$block" | grep -E "^(FAIL|ERROR): ($mod |.*\($mod[.)])" | head -10 | grep .; then
    record FAIL "$label"
  else
    record PASS "$label"
  fi
}

# ---------------------------------------------------------------- c. UI smoke
section "c. UI smoke test"
if [ "$INNER_SLICE" = "1" ]; then     # no full suite here: run it alone
  run_unittest "tests/test_ui_smoke.py" "$TMP_DIR/ui.log" \
    tests.test_ui_smoke
else
  [ "$QUIET" = "1" ] || echo "  (its result comes from the full suite, step d, which runs it)"
fi

# ---------------------------------------------------------------- d. full suite
# faulthandler: a crash prints every thread's Python stack into the log, and
# the log of a crashed run is kept
section "d. full test suite"
if [ "$INNER_SLICE" = "1" ]; then
  echo "  (slice profile: the full suite and its count floor run in the outer gate only)"
else
  PYFLAGS="-X faulthandler"
  # the same modules `unittest discover -s tests` runs, in parallel groups,
  # each with its own throw-away HOME/XDG (tools/run_suite.py)
  run_unittest "python -m unittest discover -s tests" "$TMP_DIR/suite.log" \
    --parallel-suite
  PYFLAGS=""
  if grep -q "Fatal Python error" "$TMP_DIR/suite.log" 2>/dev/null; then
    kept="$(mktemp "${TMPDIR:-/tmp}/haulbay-verify-crash-XXXXXX")" \
      && mv "$kept" "$kept.log" && cp "$TMP_DIR/suite.log" "$kept.log" \
      && echo "  the suite crashed; its full log (every thread's stack) is kept in $kept.log"
  fi
  suite_ran="$(ran_in "$TMP_DIR/suite.log")"
  min_tests="$(cat tests/MIN_TESTS 2>/dev/null || echo 0)"
  if [ -z "$suite_ran" ] || [ "$suite_ran" -lt "$min_tests" ]; then
    record FAIL "test-count floor (${suite_ran:-0} < ${min_tests})"
  else
    record PASS "test-count floor ($suite_ran >= $min_tests)"
  fi
  from_suite "tests/test_ui_smoke.py" test_ui_smoke
fi

# ---------------------------------------------------------------- e. JS tests
section "e. extension JS tests"
if "$PY" -c 'import quickjs' >/dev/null 2>&1; then
  # every tests_js/*.test.js runs in this module (one test method per file)
  if [ "$INNER_SLICE" = "1" ]; then
    run_unittest "tests/test_extension_background.py (all tests_js/*.test.js)" \
      "$TMP_DIR/js.log" tests.test_extension_background
  else
    from_suite "tests/test_extension_background.py (all tests_js/*.test.js)" \
      test_extension_background
  fi
else
  echo "quickjs is not installed; the extension JS tests cannot run."
  echo "Fix: $PY -m pip install quickjs   (or: pip install quickjs)"
  record FAIL "extension JS tests: quickjs missing (pip install quickjs)"
fi

# ---------------------------------------------------------------- f. doctor
section "f. doctor"
doctor_out="$("$PY" -m app.main --doctor 2>&1)"
doctor_rc=$?
if [ "$QUIET" = "1" ] && [ "$doctor_rc" = "0" ]; then
  :
else
  printf '%s\n' "$doctor_out"
fi
if [ "$doctor_rc" = "0" ]; then
  record PASS "python -m app.main --doctor"
else
  record FAIL "python -m app.main --doctor"
fi

# ---------------------------------------------------------------- g. public export
# The scrubbed public copy must pass this same gate. The check
# runs ./verify.sh inside that copy with HAULBAY_IN_PUBLIC_EXPORT_CHECK=1, and
# that inner run must not start the check again (recursion guard).
section "g. public export"
if [ "${HAULBAY_IN_PUBLIC_EXPORT_CHECK:-}" = "1" ]; then
  echo "  (inside the public-export check: this step belongs to the outer run)"
  record PASS "public export (inner run of the export check)"
elif HAULBAY_GATE_PROFILE="$PROFILE" bash "$ROOT/tools/check_public_export.sh" \
    >"$TMP_DIR/public.log" 2>&1; then
  record PASS "public export (exported tree passes verify.sh)"
else
  tail -40 "$TMP_DIR/public.log"
  record FAIL "public export (the exported tree does not pass verify.sh)"
fi

# ---------------------------------------------------------------- summary
printf '\n=== summary ===\n'
pass=0; fail=0; skipped_tests=0
for r in "${RESULTS[@]}"; do
  printf '  %s\n' "$r"
  case "$r" in
    PASS*) pass=$((pass+1)) ;;
    *)
      fail=$((fail+1))
      # steps that failed only because tests were skipped carry "(N skipped)"
      case "$r" in
        *\(*[0-9]\ skipped\)*)
          n=$(printf '%s' "$r" | grep -oE '\([0-9]+ skipped\)' | grep -oE '[0-9]+')
          skipped_tests=$((skipped_tests + n))
          ;;
      esac
      ;;
  esac
done
printf '\n%d passed, %d failed (%d test(s) were skipped - that counts as failing) - profile: %s\n' \
  "$pass" "$fail" "$skipped_tests" "$PROFILE"
[ "$fail" = "0" ] || exit 1
exit 0
