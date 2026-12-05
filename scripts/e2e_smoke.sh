#!/usr/bin/env bash
# 对已启动的复盘服务做端到端冒烟：载入样例 -> 定序核对 -> 补交待校验期间用原记录
# -> 校验通过后合并收紧 -> 矛盾补交被拦截并保留结论。
# 用法：BASE_URL=http://127.0.0.1:8000 bash scripts/e2e_smoke.sh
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

echo
echo "E2E 结果：PASS=$pass FAIL=$fail"
[ "$fail" -eq 0 ]
