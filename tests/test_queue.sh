#!/bin/sh
# Integration test for the queue. Uses a temporary HEAVY_HOME, so it does not
# touch a real installation. Run: sh tests/test_queue.sh
set -eu
HEAVY="$(cd "$(dirname "$0")/.." && pwd)/bin/heavy"
export HEAVY_HOME="$(mktemp -d)"
trap 'rm -rf "$HEAVY_HOME"' EXIT
fail() { echo "FAIL: $*"; exit 1; }

echo "1) one slot serializes jobs in arrival order"
OUT="$HEAVY_HOME/order.txt"
for i in 1 2 3; do
  HEAVY_SLOTS=1 python3 -I "$HEAVY" sh -c "echo start$i >> $OUT; sleep 1; echo end$i >> $OUT" 2>/dev/null &
  sleep 0.5
done
wait
[ "$(tr '\n' ' ' < "$OUT")" = "start1 end1 start2 end2 start3 end3 " ] || fail "order: $(cat "$OUT")"

echo "2) exit codes are propagated"
set +e; python3 -I "$HEAVY" sh -c 'exit 7'; rc=$?; set -e
[ "$rc" = 7 ] || fail "rc=$rc"

echo "3) nested heavy passes through (no deadlock with 1 slot)"
HEAVY_SLOTS=1 python3 -I "$HEAVY" sh -c "python3 -I '$HEAVY' echo nested-ok" | grep -q nested-ok || fail "nested"

echo "4) killing the wrapper kills the whole process group"
python3 -I "$HEAVY" sh -c "sleep 301 & sleep 301" &
W=$!; sleep 1.5; kill -TERM "$W"; sleep 1
if pgrep -f "sleep 301" >/dev/null; then fail "orphaned workers left behind"; fi

echo "5) status works"
python3 -I "$HEAVY" status | grep -q "slots:" || fail "status"

echo "all queue tests passed"
