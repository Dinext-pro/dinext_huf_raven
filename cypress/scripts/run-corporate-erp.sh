#!/usr/bin/env bash
set -uo pipefail

app_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd) || exit 1
bench_dir=${DINEXT_AI_BENCH:-$(cd -- "$app_dir/../.." && pwd)}
log_dir=${1:-$(mktemp -d)}
mkdir -p -- "$log_dir" || exit 1
log_dir=$(cd -- "$log_dir" && pwd) || exit 1
cd -- "$bench_dir" || exit 1

failures=0
for scenario in read update race delete chart; do
    log="$log_dir/raven-erp-$scenario.log"
    if DINEXT_RAVEN_CORPORATE=1 bench --site localhost run-ui-tests dinext_huf_raven \
        --headless --browser electron --spec cypress/integration/raven_corporate.js \
        --env "ravenErpCase=$scenario" 2>&1 | tee "$log" &&
        grep -Eq 'Tests:[[:space:]]+1([[:space:]]|$)' "$log" &&
        grep -Eq '(^|[^0-9])1 passing' "$log"; then
        printf 'Raven ERP %s passed (%s)\n' "$scenario" "$log"
    else
        printf 'Raven ERP %s did not pass (%s)\n' "$scenario" "$log" >&2
        failures=1
    fi
done
exit "$failures"
