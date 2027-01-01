#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
TEST_DIR="$(mktemp -d)"
trap 'rm -f -- "$TEST_DIR/oc" "$TEST_DIR/helm" "$TEST_DIR/sleep" "$TEST_DIR/attempts" "$TEST_DIR/calls" "$TEST_DIR/output"; rmdir -- "$TEST_DIR"' EXIT

cat >"$TEST_DIR/oc" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf 'oc %s\n' "$*" >>"$TEST_DIR/calls"
if [[ -n "${FAILURE_PREFIX:-}" && "$*" == "$FAILURE_PREFIX"* ]]; then
  echo "Simulated failure: $*" >&2
  exit 1
fi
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
  local build_line deploy_line restart_line rollout_line health_line
  build_line="$(grep -n '^oc start-build .* --wait$' "$TEST_DIR/calls" | cut -d: -f1)"
  deploy_line="$(grep -n '^helm upgrade .* --set deploy.enabled=true --set image.useBuildOutput=true --set image.pullPolicy=Always$' "$TEST_DIR/calls" | cut -d: -f1)"
  restart_line="$(grep -n '^oc rollout restart statefulset/kubeoptix-analyzer -n shiftwise-ai$' "$TEST_DIR/calls" | cut -d: -f1)"
  rollout_line="$(grep -n '^oc rollout status statefulset/kubeoptix-analyzer -n shiftwise-ai --timeout=300s$' "$TEST_DIR/calls" | cut -d: -f1)"
  health_line="$(grep -n '^oc get --raw ' "$TEST_DIR/calls" | head -n 1 | cut -d: -f1)"
  (( build_line < deploy_line && deploy_line < restart_line && restart_line < rollout_line && rollout_line < health_line ))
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

run_failure_case() {
  local failure_prefix="$1"
  local forbidden_command="$2"
  local status=0
  printf '0\n' >"$TEST_DIR/attempts"
  : >"$TEST_DIR/calls"
  (
    cd -- "$ROOT_DIR"
    FAILURE_PREFIX="$failure_prefix" HEALTH_SUCCEED_AFTER=1 POST_INSTALL_CLEANUP=false RESET=false \
      bash ./install.sh -f ./helm/kubeoptix-analyzer/values.example.yaml
  ) >"$TEST_DIR/output" 2>&1 || status=$?
  [[ "$status" == 1 ]]
  grep -q 'Simulated failure:' "$TEST_DIR/output"
  if grep -q "$forbidden_command" "$TEST_DIR/calls"; then
    cat "$TEST_DIR/output" >&2
    echo "Installation continued after $failure_prefix failed" >&2
    exit 1
  fi
}

run_case 1 0 1 0
echo 'PASS: successful build triggers a fresh image rollout before health checks'
run_case 3 0 3 2
echo 'PASS: transient Service failures recover and installation continues'
run_case 13 1 12 11
echo 'PASS: persistent Service failure stops installation after 12 attempts'
run_failure_case start-build 'deploy.enabled=true'
echo 'PASS: failed build prevents runtime deployment and rollout'
run_failure_case 'rollout restart' '^oc rollout status '
echo 'PASS: failed restart prevents rollout wait and health checks'
run_failure_case 'rollout status' '^oc get --raw '
echo 'PASS: failed rollout prevents health checks'
