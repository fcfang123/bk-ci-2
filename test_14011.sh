#!/usr/bin/env bash
# #14011 模板更新接口验证 —— 薄封装，实际逻辑在 test_14011.py
#
# 用法：
#   ./test_14011.sh                     # 灰度网关 + bkci-test
#   ./test_14011.sh --project bkdevops  # 换项目
#   ./test_14011.sh --no-tag            # 不带灰度 tag
#   ./test_14011.sh --direct            # 在 process 容器内直连，可验数值字段
#
# 全部参数原样透传给 test_14011.py，详见该文件 --help。
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=$(command -v python3 || command -v python)

exec "$PY" "$HERE/test_14011.py" "$@"
