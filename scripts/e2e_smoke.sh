#!/usr/bin/env bash
# 对已启动的复盘服务做端到端冒烟：载入样例 -> 定序核对 -> 补交待校验期间用原记录
# -> 校验通过后合并收紧 -> 矛盾补交被拦截并保留结论
# -> 校验与核对交错（不等待、不混用旧快照）-> 两批同时校验（相容都并入 / 互斥只并一批）。
# 用法：BASE_URL=http://127.0.0.1:8000 bash scripts/e2e_smoke.sh
# 可选：VERIFY_DELAY_MS=600 启动服务，可加大“校验进行中”窗口，交错断言更稳。
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
trap 'rm -f "$JAR"' EXIT
pass=0; fail=0

check() { # description expected actual
  local desc="$1" expected="$2" actual="$3"
  if [ "$expected" == "$actual" ]; then
    echo "  PASS  $desc => $actual"
    pass=$((pass + 1))
  else
    echo "  FAIL  $desc (期望 $expected, 实际 $actual)"
    fail=$((fail + 1))
  fi
}

echo "== 0. 页面与静态资源 =="
code=$(curl -sS -o /tmp/e2e_index.html -w '%{http_code}' "$BASE_URL/")
check "首页 HTTP 200" "200" "$code"
grep -q "跨主机时钟复盘台" /tmp/e2e_index.html && check "首页含标题" "yes" "yes" || check "首页含标题" "yes" "no"
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE_URL/static/app.js")
check "app.js HTTP 200" "200" "$code"
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE_URL/static/styles.css")
check "styles.css HTTP 200" "200" "$code"

echo "== 1. 健康检查 =="
curl -sS "$BASE_URL/api/health" | jq -e '.ok == true' >/dev/null && check "health.ok" "true" "true" || check "health.ok" "true" "false"

echo "== 2. 载入主样例（cookie 会话 + wid 头） =="
LOAD=$(curl -sS -c "$JAR" -b "$JAR" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID=$(echo "$LOAD" | jq -r '.wid')
[ -n "$WID" ] && [ "$WID" != "null" ] && check "返回 wid" "present" "present" || check "返回 wid" "present" "missing"
H=(-H "X-Workspace-Id: $WID" -H 'Content-Type: application/json')

echo "== 3. 头条事件对定序（A=网关重试, B=下游断连） =="
CHK=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "结论码" "strict_b_before_a" "$(echo "$CHK" | jq -r '.result.status')"
check "真实差下界" "-1050" "$(echo "$CHK" | jq -r '.result.true_diff_range[0]')"
check "真实差上界" "-930" "$(echo "$CHK" | jq -r '.result.true_diff_range[1]')"
check "当前依据" "original" "$(echo "$CHK" | jq -r '.using')"

echo "== 4. 歧义对与缺证对 =="
CHK2=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-reconnect-01"}')
check "同时零区间->无法判定" "undetermined" "$(echo "$CHK2" | jq -r '.result.status')"
CHK3=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-billing-job-01"}')
check "无探测连通->缺证" "missing_evidence" "$(echo "$CHK3" | jq -r '.result.status')"

echo "== 5. 补交一致探测：待校验期间仍用原记录 =="
SUP=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_ok"}')
BID=$(echo "$SUP" | jq -r '.batch.id')
check "补交批次状态" "pending" "$(echo "$SUP" | jq -r '.batch.status')"
CHK_PENDING=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "待校验期间范围不变(下界)" "-1050" "$(echo "$CHK_PENDING" | jq -r '.result.true_diff_range[0]')"
check "待校验期间 pending 批次计数" "1" "$(echo "$CHK_PENDING" | jq -r '.pending_batches | length')"

echo "== 6. 执行校验 -> 通过并合并 -> 范围收紧 =="
VER=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements/$BID/verify" -d '{}')
check "校验结果" "verified" "$(echo "$VER" | jq -r '.batch.status')"
CHK_MERGED=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "合并后结论码" "strict_b_before_a" "$(echo "$CHK_MERGED" | jq -r '.result.status')"
check "合并后收紧下界" "-1010" "$(echo "$CHK_MERGED" | jq -r '.result.true_diff_range[0]')"
check "合并后收紧上界" "-988" "$(echo "$CHK_MERGED" | jq -r '.result.true_diff_range[1]')"
check "当前依据" "merged" "$(echo "$CHK_MERGED" | jq -r '.using')"

echo "== 7. 矛盾补交：校验拦截、列出冲突探测、原结论保留 =="
SUPBAD=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_bad"}')
BID_BAD=$(echo "$SUPBAD" | jq -r '.batch.id')
VERBAD=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements/$BID_BAD/verify" -d '{}')
check "矛盾批次状态" "rejected" "$(echo "$VERBAD" | jq -r '.batch.status')"
check "冲突组数量" "1" "$(echo "$VERBAD" | jq -r '.batch.verification.conflicts | length')"
if echo "$VERBAD" | jq -e '.batch.verification.conflicts[0].probe_ids | any(. == "probe-gw-ds-conflict")' >/dev/null; then
  check "冲突含补交探测" "true" "true"
else
  check "冲突含补交探测" "true" "false: $(echo "$VERBAD" | jq -c '.batch.verification.conflicts[0].probe_ids')"
fi
CHK_AFTER_BAD=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "被拒矛盾不影响已合并的一致补交(下界)" "-1010" "$(echo "$CHK_AFTER_BAD" | jq -r '.result.true_diff_range[0]')"

echo "== 8. 全新工作区直接补交矛盾样例 -> 保留原始两跳结论 =="
JAR2="$(mktemp)"
LOAD2=$(curl -sS -c "$JAR2" -b "$JAR2" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID2=$(echo "$LOAD2" | jq -r '.wid')
H2=(-H "X-Workspace-Id: $WID2" -H 'Content-Type: application/json')
SUPBAD2=$(curl -sS -b "$JAR2" "${H2[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_bad"}')
BID_BAD2=$(echo "$SUPBAD2" | jq -r '.batch.id')
curl -sS -b "$JAR2" "${H2[@]}" -X POST "$BASE_URL/api/supplements/$BID_BAD2/verify" -d '{}' >/dev/null
CHK_PRESERVE=$(curl -sS -b "$JAR2" "${H2[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "矛盾拦截后保留原结论下界" "-1050" "$(echo "$CHK_PRESERVE" | jq -r '.result.true_diff_range[0]')"
check "矛盾拦截后保留原结论上界" "-930" "$(echo "$CHK_PRESERVE" | jq -r '.result.true_diff_range[1]')"
rm -f "$JAR2"

echo "== 9. 核对与校验交错：核对不等待、快照自洽 =="
# 全新工作区：提交一致补交后，立即连续核对两次；若服务以 VERIFY_DELAY_MS 放大了
# 校验窗口，则核对可能正好落在校验进行中，此时结果必须是原记录且 pending 状态为
# verifying（同一快照），不能出现旧范围配 merged 依据。
JAR3="$(mktemp)"
LOAD3=$(curl -sS -c "$JAR3" -b "$JAR3" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID3=$(echo "$LOAD3" | jq -r '.wid')
H3=(-H "X-Workspace-Id: $WID3" -H 'Content-Type: application/json')
SUP3=$(curl -sS -b "$JAR3" "${H3[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_ok"}')
BID3=$(echo "$SUP3" | jq -r '.batch.id')

# 后台发起校验，同时立刻发起核对；记录核对耗时。
curl -sS -b "$JAR3" "${H3[@]}" -X POST "$BASE_URL/api/supplements/$BID3/verify" -d '{}' \
  -o /tmp/e2e_verify3.json &
VPID=$!
sleep 0.05   # 让校验先进入 verifying 窗口
T0=$(date +%s%N)
CHK_CONC=$(curl -sS -b "$JAR3" "${H3[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
T1=$(date +%s%N)
wait "$VPID" || true
ELAPSED_MS=$(( (T1 - T0) / 1000000 ))

# 核对响应内部必须自洽：using 与有效探测集合、批次计数、范围三者同源。
CONSISTENT=$(echo "$CHK_CONC" | jq -r '
  (.snapshot.effective_probe_count == (.effective_probe_ids | length)) and
  (.pending_batches | length) == .snapshot.pending_count and
  (.verified_batches | length) == .snapshot.verified_count and
  (if .using == "original" then (.effective_probe_ids == .base_probe_ids) else true end)
')
check "交错核对快照自洽" "true" "$CONSISTENT"
if echo "$CHK_CONC" | jq -e '.using == "original"' >/dev/null; then
  check "交错核对仍用原记录范围(下界)" "-1050" "$(echo "$CHK_CONC" | jq -r '.result.true_diff_range[0]')"
  check "交错核对批次状态为 verifying/pending" "true" \
    "$(echo "$CHK_CONC" | jq -r '[.pending_batches[].status] | all(. == "verifying" or . == "pending")')"
else
  # 校验已在核对取快照前完成：则必须是合并结果且无 pending。
  check "校验先完成时核对用合并记录(下界)" "-1010" "$(echo "$CHK_CONC" | jq -r '.result.true_diff_range[0]')"
  check "校验先完成时无 pending" "0" "$(echo "$CHK_CONC" | jq -r '.pending_batches | length')"
fi
echo "  INFO  交错核对耗时 ${ELAPSED_MS} ms（应远小于校验耗时）"
check "交错核对未等待校验(<800ms)" "true" "$([ "$ELAPSED_MS" -lt 800 ] && echo true || echo false)"

VER3=$(cat /tmp/e2e_verify3.json)
check "交错场景校验结果" "verified" "$(echo "$VER3" | jq -r '.batch.status')"
AFTER3=$(curl -sS -b "$JAR3" "${H3[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "校验通过后新核对用合并记录" "merged" "$(echo "$AFTER3" | jq -r '.using')"
check "校验通过后范围收紧(下界)" "-1010" "$(echo "$AFTER3" | jq -r '.result.true_diff_range[0]')"
rm -f "$JAR3" /tmp/e2e_verify3.json

echo "== 10. 两批同时校验（相容）：两批都并入 =="
JAR4="$(mktemp)"
LOAD4=$(curl -sS -c "$JAR4" -b "$JAR4" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID4=$(echo "$LOAD4" | jq -r '.wid')
H4=(-H "X-Workspace-Id: $WID4" -H 'Content-Type: application/json')
ID_OK=$(curl -sS -b "$JAR4" "${H4[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_ok"}' | jq -r '.batch.id')
ID_PEER=$(curl -sS -b "$JAR4" "${H4[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_peer_ok"}' | jq -r '.batch.id')
curl -sS -b "$JAR4" "${H4[@]}" -X POST "$BASE_URL/api/supplements/$ID_OK/verify" -d '{}' -o /tmp/e2e_v_ok.json &
P1=$!
curl -sS -b "$JAR4" "${H4[@]}" -X POST "$BASE_URL/api/supplements/${ID_PEER}/verify" -d '{}' -o /tmp/e2e_v_peer.json &
P2=$!
wait "$P1"; wait "$P2"
check "相容批次A校验结果" "verified" "$(jq -r '.batch.status' /tmp/e2e_v_ok.json)"
check "相容批次B校验结果" "verified" "$(jq -r '.batch.status' /tmp/e2e_v_peer.json)"
CHK4=$(curl -sS -b "$JAR4" "${H4[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "相容两批都并入(有效探测数=4)" "4" "$(echo "$CHK4" | jq -r '.effective_probe_ids | length')"
check "相容两批都并入(verified 批次数=2)" "2" "$(echo "$CHK4" | jq -r '.verified_batches | length')"
check "相容两批合并后范围(下界)" "-1008" "$(echo "$CHK4" | jq -r '.result.true_diff_range[0]')"
check "相容两批合并后范围(上界)" "-990" "$(echo "$CHK4" | jq -r '.result.true_diff_range[1]')"
rm -f "$JAR4" /tmp/e2e_v_ok.json /tmp/e2e_v_peer.json

echo "== 11. 两批同时校验（互斥）：只并入一批并列出冲突探测 =="
JAR5="$(mktemp)"
LOAD5=$(curl -sS -c "$JAR5" -b "$JAR5" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID5=$(echo "$LOAD5" | jq -r '.wid')
H5=(-H "X-Workspace-Id: $WID5" -H 'Content-Type: application/json')
ID_OK5=$(curl -sS -b "$JAR5" "${H5[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_ok"}' | jq -r '.batch.id')
ID_BAD5=$(curl -sS -b "$JAR5" "${H5[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_peer_bad"}' | jq -r '.batch.id')
curl -sS -b "$JAR5" "${H5[@]}" -X POST "$BASE_URL/api/supplements/$ID_OK5/verify" -d '{}' -o /tmp/e2e_v_ok5.json &
Q1=$!
curl -sS -b "$JAR5" "${H5[@]}" -X POST "$BASE_URL/api/supplements/$ID_BAD5/verify" -d '{}' -o /tmp/e2e_v_bad5.json &
Q2=$!
wait "$Q1"; wait "$Q2"
S_OK5=$(jq -r '.batch.status' /tmp/e2e_v_ok5.json)
S_BAD5=$(jq -r '.batch.status' /tmp/e2e_v_bad5.json)
check "互斥两批恰好一批通过" "true" "$([ "$(printf '%s\n%s' "$S_OK5" "$S_BAD5" | sort -u | tr '\n' ' ')" == "rejected verified " ] && echo true || echo false)"
# 找被拒批次，检查冲突探测同时含两批探测且标注来源批次
REJ_FILE=/tmp/e2e_v_ok5.json
[ "$S_OK5" == "rejected" ] || REJ_FILE=/tmp/e2e_v_bad5.json
CONFLICT_IDS=$(jq -r '[.batch.verification.conflicts[0].probes[].probe_id] | join(",")' "$REJ_FILE")
BATCHES=$(jq -r '[.batch.verification.conflicts[0].probes[].batch_id] | unique | length' "$REJ_FILE")
check "被拒批次冲突含直连探测" "true" "$(echo "$CONFLICT_IDS" | grep -q 'probe-gw-ds-direct-ok' && echo true || echo false)"
check "被拒批次冲突含互斥探测" "true" "$(echo "$CONFLICT_IDS" | grep -q 'probe-gw-ds-peer-conflict' && echo true || echo false)"
check "冲突探测来自两个批次" "2" "$BATCHES"
CHK5=$(curl -sS -b "$JAR5" "${H5[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "互斥场景只并入一批(verified=1)" "1" "$(echo "$CHK5" | jq -r '.verified_batches | length')"
check "互斥场景仍用 merged" "merged" "$(echo "$CHK5" | jq -r '.using')"
rm -f "$JAR5" /tmp/e2e_v_ok5.json /tmp/e2e_v_bad5.json

echo
echo "E2E 结果：PASS=$pass FAIL=$fail"
[ "$fail" -eq 0 ]
