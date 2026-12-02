"""docs/ 裡「變數｜預設」表格的預設值和鍵清單（integration.env_rules.KEYS）一致。

掃描 docs/*.md 中表頭第一欄是「變數」、第二欄以「預設」開頭的表格（「舊名」「已移除」兩節不算），
之後新增的文件也會自動涵蓋。

預設欄的寫法：
- 清單有預設值：寫成 `值`（布林寫 `0` 或 `1`）；空字串寫 *(空)*。
- 清單沒有預設值（未設定時不使用，或由程式推算）：寫成 *(說明)*，例如 *(未設定)*。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from integration.env_rules import KEYS, VALID, KeySpec, classify_bool

ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT / "docs"
SKIPPED_SECTIONS = {"舊名", "已移除"}
KEY_RE = re.compile(r"`([A-Z][A-Z0-9_]*)`")
TICK_RE = re.compile(r"`([^`]*)`")
EMPTY_MARKERS = {"*(空)*", "*(空字串)*"}
KEY_SEPARATOR = " / "
NUMERIC_TYPES = {"int", "float", "port"}


@dataclass(frozen=True)
class Row:
    path: Path
    line: int
    key: str
    cell: str

    @property
    def where(self) -> str:
        return f"{self.path.relative_to(ROOT)}:{self.line}"


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_default_header(cells: list[str]) -> bool:
    return len(cells) > 1 and cells[0] == "變數" and cells[1].startswith("預設")


def _scan(path: Path) -> tuple[list[Row], list[str]]:
    """回傳 (每個鍵一列, 結構問題)。一列有多個鍵時，預設欄依 ` / ` 對應；只有一個值時套用到每個鍵。"""
    rows: list[Row] = []
    problems: list[str] = []
    in_table = skipped = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("#"):
            skipped = line.lstrip("#").strip() in SKIPPED_SECTIONS
            in_table = False
            continue
        if not line.startswith("|"):
            in_table = False
            continue
        cells = _cells(line)
        if _is_default_header(cells):
            in_table = not skipped
            continue
        if not in_table or set(cells[0]) <= set("-: "):
            continue
        keys = KEY_RE.findall(cells[0])
        values = [v.strip() for v in cells[1].split(KEY_SEPARATOR)] if len(keys) > 1 else [cells[1]]
        if len(values) == 1:
            values *= len(keys)
        if len(values) != len(keys):
            problems.append(f"{path.name}:{number} {' / '.join(keys)}: 預設欄有 {len(values)} 個值，和鍵數 {len(keys)} 不同")
            continue
        rows.extend(Row(path, number, key, value) for key, value in zip(keys, values))
    return rows, problems


def _all_rows() -> tuple[list[Row], list[str]]:
    rows: list[Row] = []
    problems: list[str] = []
    for path in sorted(DOCS_DIR.glob("*.md")):
        found, issues = _scan(path)
        rows += found
        problems += issues
    return rows, problems


def _is_description(cell: str) -> bool:
    return cell.startswith("*(") and cell.endswith(")*")


def _first_value(cell: str) -> str | None:
    if cell in EMPTY_MARKERS:
        return ""
    if _is_description(cell):
        return None
    match = TICK_RE.search(cell)
    return match.group(1) if match else None


def _same_value(spec: KeySpec, documented: str, listed: str) -> bool:
    if spec.type in NUMERIC_TYPES or spec.match == "int":
        try:
            return float(documented) == float(listed)
        except ValueError:
            return False
    return documented == listed


def _problem(row: Row, listed: str | None, reason: str) -> str:
    return f"{row.where} {row.key}: 文件={row.cell!r} 清單={listed!r}（{reason}）"


def _check(row: Row) -> str | None:
    spec = KEYS[row.key]
    documented = _first_value(row.cell)
    if spec.default is not None:
        if documented is None:
            return _problem(row, spec.default, "清單有預設值，文件沒有寫出值")
        if spec.type == "bool":
            if classify_bool(documented)[0] != VALID or documented != spec.default:
                return _problem(row, spec.default, "布林預設請寫 0 或 1，並和清單相同")
            return None
        if not _same_value(spec, documented, spec.default):
            return _problem(row, spec.default, "值不同")
        return None
    if not _is_description(row.cell):
        return _problem(row, None, "清單沒有預設值，文件應寫成 *(…)* 說明")
    return None


def test_default_tables_are_found_in_env_md() -> None:
    files = {row.path.name for row in _all_rows()[0]}

    assert "ENV.md" in files


def test_default_table_keys_are_listed() -> None:
    rows, _ = _all_rows()
    unknown = [f"{row.where} {row.key}" for row in rows if row.key not in KEYS]

    assert unknown == [], "表格裡的鍵不在鍵清單：\n" + "\n".join(unknown)


def test_default_cells_match_key_list() -> None:
    rows, problems = _all_rows()
    problems += [p for row in rows if row.key in KEYS and (p := _check(row))]

    assert problems == [], "文件的預設值和鍵清單不一致：\n" + "\n".join(problems)


def test_multi_key_cells_are_split_or_shared(tmp_path: Path) -> None:
    doc = tmp_path / "SAMPLE.md"
    doc.write_text(
        "## 範例\n\n"
        "| 變數 | 預設 | 說明 |\n| --- | --- | --- |\n"
        "| `A_X` / `A_Y` | `1` / `2` | 各自對應。 |\n"
        "| `B_X` / `B_Y` | *(未設定)* | 共用。 |\n"
        "| `C_X` / `C_Y` / `C_Z` | `1` / `2` | 個數不合。 |\n\n"
        "## 舊名\n\n"
        "| 變數 | 預設 | 說明 |\n| --- | --- | --- |\n"
        "| `D_X` | `1` | 不算。 |\n",
        encoding="utf-8",
    )

    rows, problems = _scan(doc)

    assert [(r.key, r.cell) for r in rows] == [
        ("A_X", "`1`"), ("A_Y", "`2`"), ("B_X", "*(未設定)*"), ("B_Y", "*(未設定)*"),
    ]
    assert len(problems) == 1 and "C_X / C_Y / C_Z" in problems[0]
