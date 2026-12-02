"""docs/ENV.md 與 .env.example 和鍵清單（integration.env_rules.KEYS）一致。

只比對 integration_core 自己的鍵；app 以 register() 補上的鍵寫在 app 的 docs/ENV.md。
"""
from __future__ import annotations

import re
from pathlib import Path

from integration.env_rules import KEYS, check_env

ROOT = Path(__file__).resolve().parents[1]
ENV_MD = ROOT / "docs" / "ENV.md"
TEMPLATE = ROOT / ".env.example"
LEGACY_SECTION = "## 舊名"
REMOVED_SECTION = "## 已移除"
TEMPLATE_KEY_RE = re.compile(r"^#?\s*([A-Z][A-Z0-9_]*)=", re.M)
TEMPLATE_VALUE_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$", re.M)
CELL_KEY_RE = re.compile(r"`([A-Z][A-Z0-9_]*)`")


def _sections() -> dict[str, str]:
    """ENV.md 依 `## ` 標題切開（第一個標題之前的內容不算）。"""
    sections: dict[str, str] = {}
    current = None
    for line in ENV_MD.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current = line.strip()
            sections[current] = ""
        elif current is not None:
            sections[current] += line + "\n"
    return sections


def _table_keys(text: str) -> set[str]:
    """表格每一列第一欄裡用反引號標示的鍵名。"""
    found: set[str] = set()
    for line in text.splitlines():
        if line.startswith("| `"):
            found.update(CELL_KEY_RE.findall(line.split("|")[1]))
    return found


def _mentions(text: str, key: str) -> bool:
    return re.search(rf"(?<![A-Z0-9_]){re.escape(key)}(?![A-Z0-9_])", text) is not None


def test_env_md_table_keys_match_the_key_list() -> None:
    documented = set().union(*(_table_keys(text) for text in _sections().values()))

    assert sorted(documented - set(KEYS)) == [], "ENV.md 有清單外的鍵"
    assert sorted(set(KEYS) - documented) == [], "清單裡的鍵沒有寫進 ENV.md"


def test_legacy_keys_only_appear_in_the_legacy_table_with_their_new_names() -> None:
    sections = _sections()
    legacy = {n: s for n, s in KEYS.items() if s.category == "G"}
    rows = [line for line in sections[LEGACY_SECTION].splitlines() if line.startswith("| `")]
    by_key = {CELL_KEY_RE.findall(line.split("|")[1])[0]: line for line in rows}

    assert set(by_key) == set(legacy)
    for name, spec in legacy.items():
        assert f"`{spec.replaced_by}`" in by_key[name]
    elsewhere = sorted(n for title, text in sections.items() if title != LEGACY_SECTION
                       for n in legacy if n in _table_keys(text))
    assert elsewhere == []


def test_removed_keys_only_appear_in_the_removed_section() -> None:
    sections = _sections()
    removed = {n for n, s in KEYS.items() if s.category == "H"}

    assert _table_keys(sections[REMOVED_SECTION]) == removed
    elsewhere = sorted({n for title, text in sections.items() if title != REMOVED_SECTION
                        for n in removed if _mentions(text, n)})
    assert elsewhere == []


def test_template_keys_are_documented_and_current() -> None:
    keys = TEMPLATE_KEY_RE.findall(TEMPLATE.read_text(encoding="utf-8"))
    documented = set().union(*(_table_keys(text) for text in _sections().values()))

    assert keys, "範本裡沒有找到任何鍵"
    assert sorted(set(keys) - documented) == []
    assert sorted(k for k in keys if KEYS[k].category in {"G", "H"}) == []


def test_template_values_pass_the_startup_check() -> None:
    env = dict(TEMPLATE_VALUE_RE.findall(TEMPLATE.read_text(encoding="utf-8")))

    assert env["PHASE_PUBLISH_BACKEND"] == "mqtt"
    assert [str(issue) for issue in check_env(env)] == []
