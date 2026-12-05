#!/usr/bin/env bash
# 交付前自测：运行核心求解器与 Flask API 的 unittest 套件。
# 优先使用项目依赖；若系统 Python 没有 Flask，可通过 VENDOR_DIR 指向
# 用 `pip install --target` 准备的依赖目录（沙箱自测用 /tmp/pyvendor）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
for d in "${VENDOR_DIR:-}" "$ROOT/.vendor" /tmp/pyvendor; do
  if [ -n "${d:-}" ] && [ -d "$d" ]; then
    export PYTHONPATH="$d:$PYTHONPATH"
  fi
done

echo "== Python: $(python3 --version) =="
python3 - <<'PY'
import flask  # noqa: F401
print("Flask", flask.__version__ if hasattr(flask, "__version__") else "ok")
PY

echo "== 生成/校验样例 =="
python3 scripts/build_sample.py

echo "== 运行 unittest =="
python3 -m unittest discover -s tests -p "test_*.py" -v
