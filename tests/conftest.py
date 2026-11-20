"""Pytest fixtures for integration_core tests."""
from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"

# 【重要節點：只加入本專案原始碼；smart-workflow 一律用 uv.lock 安裝的版本】
# 專案外的同層 checkout 不受版本控管，放進來會讓測試用到和 lock 不同的版本。
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for module_name in list(sys.modules):
    if module_name == "integration" or module_name.startswith("integration."):
        sys.modules.pop(module_name)
