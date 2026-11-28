"""Coding benchmark catalog and task-selection helpers.

The catalog is generated from the PRDBench task data shipped with the runner
image (``backend/app/data/prdbench_catalog.json``).  Keeping the metadata in
the control plane lets the browser show a description for every task number
without exposing the dataset itself.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Iterable, List, Optional

CATALOG_PATH = Path(__file__).resolve().parent / "data" / "prdbench_catalog.json"


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 0, "suites": [], "platforms": []}
    return data if isinstance(data, dict) else {"version": 0, "suites": [], "platforms": []}


def coding_suite() -> dict:
    for suite in load_catalog().get("suites", []):
        if suite.get("id") == "coding":
            return suite
    return {}


def coding_cases() -> dict[str, dict]:
    return {
        str(case.get("id")): case
        for case in coding_suite().get("cases", [])
        if case.get("id") is not None
    }


def coding_case_ids() -> List[str]:
    return list(coding_cases())


def claw_suite() -> dict:
    for suite in load_catalog().get("suites", []):
        if suite.get("id") == "claw":
            return suite
    return {}


def claw_cases() -> dict[str, dict]:
    return {
        str(case.get("id")): case
        for case in claw_suite().get("cases", [])
        if case.get("id") is not None
    }


def parse_task_selection(value: str) -> List[str]:
    """Parse ``1``, ``1-3``, ``1,3-5`` into a sorted, de-duplicated ID list."""
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("请选择至少一个任务编号")
    result: set[int] = set()
    for part in raw.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            pieces = part.split("-")
            if len(pieces) != 2:
                raise ValueError(f"无法解析任务范围：{part}")
            try:
                start, end = int(pieces[0].strip()), int(pieces[1].strip())
            except ValueError as exc:
                raise ValueError(f"无法解析任务范围：{part}") from exc
            if start < 1 or end < 1 or start > end:
                raise ValueError(f"任务范围不合法：{part}")
            if end - start > 1000:
                raise ValueError("单次任务范围过大")
            result.update(range(start, end + 1))
        else:
            try:
                task_id = int(part)
            except ValueError as exc:
                raise ValueError(f"任务编号必须是正整数：{part}") from exc
            if task_id < 1:
                raise ValueError(f"任务编号必须是正整数：{part}")
            result.add(task_id)
    if not result:
        raise ValueError("请选择至少一个任务编号")
    return [str(i) for i in sorted(result)]


def compress_task_ids(task_ids: Iterable[str | int]) -> str:
    """Compress selected IDs into a compact ``1-3,5`` string."""
    numbers = sorted({int(value) for value in task_ids})
    if not numbers:
        return ""
    ranges: List[str] = []
    start = prev = numbers[0]
    for number in numbers[1:]:
        if number == prev + 1:
            prev = number
            continue
        ranges.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = number
    ranges.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(ranges)


def normalize_coding_tasks(value: str, *, max_cases: int = 300) -> tuple[str, List[str]]:
    """Validate against the catalog and return ``(canonical, case_ids)``."""
    task_ids = parse_task_selection(value)
    known = coding_cases()
    if known:
        unknown = [task_id for task_id in task_ids if task_id not in known]
        if unknown:
            preview = ", ".join(unknown[:10])
            suffix = "..." if len(unknown) > 10 else ""
            raise ValueError(f"未知任务编号：{preview}{suffix}")
    if len(task_ids) > max_cases:
        raise ValueError(f"任务数量超过上限 {max_cases}")
    return compress_task_ids(task_ids), task_ids


def platform_defaults(platform: str) -> Optional[dict]:
    for item in load_catalog().get("platforms", []):
        if item.get("id") == platform:
            return item
    return None
