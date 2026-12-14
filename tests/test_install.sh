#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
TEST_DIR="$(mktemp -d)"
trap 'rm -f -- "$TEST_DIR/oc" "$TEST_DIR/helm" "$TEST_DIR/sleep" "$TEST_DIR/attempts" "$TEST_DIR/calls" "$TEST_DIR/output"; rmdir -- "$TEST_DIR"' EXIT

cat >"$TEST_DIR/oc" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf 'oc %s\n' "$*" >>"$TEST_DIR/calls"
case "$*" in
  *--raw*)
    [[ "$*" == *"/services/http:analyzer-api:http/proxy/health --request-timeout=10s" ]]
    attempts="$(<"$TEST_DIR/attempts")"
    attempts=$((attempts + 1))
    printf '%s\n' "$attempts" >"$TEST_DIR/attempts"
    if (( attempts < HEALTH_SUCCEED_AFTER )); then
      echo 'ServiceUnavailable: no endpoints available' >&2
      exit 1
    fi
    printf '{"status":"ok"}\n'
    ;;
  "get bc "*) printf 'kubeoptix-analyzer' ;;
  "get statefulset "*) printf 'kubeoptix-analyzer' ;;
  "get service "*) printf 'analyzer-api' ;;
esac
EOF

cat >"$TEST_DIR/helm" <<'EOF'
#!/usr/bin/env bash
printf 'helm %s\n' "$*" >>"$TEST_DIR/calls"
EOF

cat >"$TEST_DIR/sleep" <<'EOF'
#!/usr/bin/env bash
printf 'sleep %s\n' "$*" >>"$TEST_DIR/calls"
EOF

chmod +x "$TEST_DIR/oc" "$TEST_DIR/helm" "$TEST_DIR/sleep"
export TEST_DIR
export PATH="$TEST_DIR:$PATH"

run_case() {
  local succeed_after="$1"
  local expected_status="$2"
  local expected_attempts="$3"
  local expected_sleeps="$4"
  local status=0
  printf '0\n' >"$TEST_DIR/attempts"
  : >"$TEST_DIR/calls"

  (
    cd -- "$ROOT_DIR"
    HEALTH_SUCCEED_AFTER="$succeed_after" POST_INSTALL_CLEANUP=false RESET=false \
      bash ./install.sh -f ./helm/kubeoptix-analyzer/values.example.yaml
  ) >"$TEST_DIR/output" 2>&1 || status=$?

  if [[ "$status" != "$expected_status" ||
        "$(<"$TEST_DIR/attempts")" != "$expected_attempts" ]]; then
    cat "$TEST_DIR/output" >&2
    echo "Unexpected status or health-check attempt count" >&2
    exit 1
  fi

  local sleeps
  sleeps="$(grep -c '^sleep 5$' "$TEST_DIR/calls" || true)"
  [[ "$sleeps" == "$expected_sleeps" ]]
  if [[ "$expected_status" == 0 ]]; then
    grep -q '^helm status ' "$TEST_DIR/calls"
    grep -q 'Installation and Service health check completed successfully' "$TEST_DIR/output"
  else
    grep -q 'after 12 attempts' "$TEST_DIR/output"
    if grep -q '^helm status ' "$TEST_DIR/calls"; then
      echo "Installation continued after health-check exhaustion" >&2
      exit 1
    fi
  fi
}

run_case 1 0 1 0
echo 'PASS: immediate health success does not retry'
run_case 3 0 3 2
echo 'PASS: transient Service failures recover and installation continues'
run_case 13 1 12 11
echo 'PASS: persistent Service failure stops installation after 12 attempts'
