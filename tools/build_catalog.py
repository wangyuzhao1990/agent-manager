#!/usr/bin/env python3
"""Rebuild ``backend/app/data/prdbench_catalog.json`` from the benchmark data.

The catalog is what the web console shows in its case picker.  Besides the
task title/description it carries an objective, reproducible *complexity*
score for every case, built from the dataset itself instead of hand labels:

coding (PRDBench)
    requirement  0-25  PRD 体量 + 章节数
    verification 0-25  评测指标 / 测试用例数量
    interaction  0-20  交互式 CLI、文件比对、单元测试的占比
    data         0-15  aux_data 依赖文件数量与体积
    output       0-15  文件比对指标 + expected_* 产物数量

claw (Claw-Eval / codex_claw_bench.py)
    instruction  0-20  prompt 长度（显式要求越多越复杂）
    input        0-25  附件模态（视频 > 音频 > 图片 > 文档 > 数据）与体量
    interaction  0-20  多轮 / 视频理解 / 网页生成 / 工具型任务
    domain       0-20  任务类别的基础难度
    output       0-15  交付物复杂度

Both rubrics are 0-100 and share the buckets 低 (0-29) / 中 (30-49) /
高 (50-69) / 超高 (70-100).  Scores are heuristics: they rank and bucket
cases, they are not a substitute for human difficulty annotation.

Usage (development machine, datasets required)::

    python3 tools/build_catalog.py            # rewrite the catalog
    python3 tools/build_catalog.py --check    # exit 1 if catalog is stale

Default datasets: ``$AGENT_TEST_ROOT/prdbench/PRDBench`` and
``$AGENT_TEST_ROOT/claw-eval`` with ``AGENT_TEST_ROOT=/root/agent_test``.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = REPO_ROOT / "backend" / "app" / "data" / "prdbench_catalog.json"
AGENT_TEST_ROOT = Path(os.environ.get("AGENT_TEST_ROOT", "/root/agent_test"))

LEVEL_ORDER = {"general": 0, "multi_turn": 1, "multimodal": 2}
COMPLEXITY_BUCKETS = [
    {"id": "low", "label": "低", "min": 0, "max": 29},
    {"id": "medium", "label": "中", "min": 30, "max": 49},
    {"id": "high", "label": "高", "min": 50, "max": 69},
    {"id": "ultra", "label": "超高", "min": 70, "max": 100},
]
COMPLEXITY_MODEL = {
    "version": 1,
    "scale": {"min": 0, "max": 100},
    "buckets": COMPLEXITY_BUCKETS,
    "coding_dimensions": {
        "requirement": "PRD 字符数与章节数，0-25",
        "verification": "评测指标数量，0-25",
        "interaction": "交互式 CLI / 文件比对 / 单元测试占比，0-20",
        "data": "aux_data 依赖文件数量与体积，0-15",
        "output": "文件比对指标与 expected_* 产物数量，0-15",
    },
    "claw_dimensions": {
        "instruction": "prompt 长度，0-20",
        "input": "附件模态（视频>音频>图片>文档>数据）与体量，0-25",
        "interaction": "多轮 / 视频理解 / 网页生成 / 工具型任务，0-20",
        "domain": "任务类别基础难度，0-20",
        "output": "交付物复杂度，0-15",
    },
    "notes": "基于数据集客观统计的启发式难度评分，用于排序与分档，不等同于人工难度标注。",
}

# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def bucket(score: float) -> str:
    if score >= 70:
        return "超高"
    if score >= 50:
        return "高"
    if score >= 30:
        return "中"
    return "低"


def complexity(score: float, dimensions: Dict[str, float]) -> Dict[str, Any]:
    score = round(max(0.0, min(100.0, score)), 1)
    return {
        "level": bucket(score),
        "score": score,
        "dimensions": {key: round(value, 1) for key, value in dimensions.items()},
    }


def natural_key(value: str) -> Tuple[int, str, str]:
    """Sort keys like 1/T001/C01/M001 by their numeric part ascending."""
    text = str(value)
    match = re.match(r"^([A-Za-z]*)(\d+)(.*)$", text)
    if not match:
        return (sys.maxsize, text, "")
    return (int(match.group(2)), match.group(1).lower(), match.group(3).lower())


def compact(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def read_parquet(path: Path) -> List[dict]:
    try:
        import pyarrow.parquet as pq  # type: ignore

        return pq.read_table(path).to_pylist()
    except ImportError:
        import pandas as pd  # type: ignore

        frame = pd.read_parquet(path)
        rows = frame.to_dict("records")
        for row in rows:
            for key, value in list(row.items()):
                if hasattr(value, "tolist"):
                    row[key] = value.tolist()
        return rows


# ---------------------------------------------------------------------------
# coding (PRDBench)
# ---------------------------------------------------------------------------

CODING_WEIGHTS = {"shell_interaction": 1.0, "file_comparison": 0.8, "unit_test": 0.35}


def coding_metrics(task_dir: Path, aux_files: Iterable[str]) -> Optional[dict]:
    prd_path = task_dir / "src" / "PRD.md"
    plan_path = task_dir / "evaluation" / "detailed_test_plan.json"
    if not prd_path.exists() or not plan_path.exists():
        return None

    prd = prd_path.read_text(encoding="utf-8", errors="ignore")
    prd_chars = len(prd)
    headings = len(re.findall(r"(?m)^#{1,6}\s", prd))
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = []
    plan = plan if isinstance(plan, list) else []
    metrics_count = len(plan)
    types: Counter = Counter()
    test_cases = 0
    for metric in plan:
        if not isinstance(metric, dict):
            continue
        types[str(metric.get("type") or "unknown")] += 1
        cases = metric.get("testcases")
        test_cases += len(cases) if isinstance(cases, list) else 0

    weighted = sum(CODING_WEIGHTS.get(key, 0.5) * count for key, count in types.items())
    interaction = min(weighted / max(metrics_count, 1), 1.0) * 20

    aux_bytes = 0
    aux_count = 0
    for name in aux_files:
        path = task_dir / str(name)
        try:
            aux_bytes += path.stat().st_size
            aux_count += 1
        except OSError:
            continue
    data = min(aux_count / 4, 1.0) * 10
    if aux_bytes:
        data += min(math.log10(1 + aux_bytes) / math.log10(1 + 5e7), 1.0) * 5

    expected = len(glob.glob(str(task_dir / "evaluation" / "expected_*")))
    file_comparisons = types.get("file_comparison", 0)
    output = min(file_comparisons / 8, 1.0) * 10 + min(expected / 10, 1.0) * 5

    requirement = min(prd_chars / 15000, 1.0) * 20 + min(headings / 20, 1.0) * 5
    verification = min(metrics_count / 40, 1.0) * 25

    dimensions = {
        "requirement": requirement,
        "verification": verification,
        "interaction": interaction,
        "data": data,
        "output": output,
    }
    score = sum(dimensions.values())
    return {
        "complexity": complexity(score, dimensions),
        "metrics": {
            "prd_chars": prd_chars,
            "prd_headings": headings,
            "eval_metrics": metrics_count,
            "eval_testcases": test_cases,
            "metric_types": dict(sorted(types.items())),
            "aux_files": aux_count,
            "aux_bytes": aux_bytes,
            "expected_artifacts": expected,
        },
    }


def prd_fallback(prd_path: Path) -> Tuple[str, str]:
    text = prd_path.read_text(encoding="utf-8", errors="ignore")
    lines = [line.strip("# ").strip() for line in text.splitlines() if line.strip()]
    title = lines[0] if lines else prd_path.parent.parent.name
    return compact(title, 120), compact(text, 400)


def update_coding(catalog: dict, prdbench_root: Path, aux_data: dict) -> None:
    suite = next((s for s in catalog.get("suites", []) if s.get("id") == "coding"), None)
    if suite is None:
        raise SystemExit("catalog has no coding suite")
    existing = {str(case.get("id")): case for case in suite.get("cases", []) if case.get("id") is not None}
    cases: List[dict] = []
    task_dirs = [path for path in prdbench_root.iterdir() if path.is_dir() and path.name.isdigit()]
    for task_dir in sorted(task_dirs, key=lambda p: int(p.name)):
        task_id = task_dir.name
        metrics = coding_metrics(task_dir, aux_data.get(task_id, []) or [])
        if metrics is None:
            continue
        case = dict(existing.get(task_id) or {})
        if not case.get("title") or not case.get("description"):
            title, description = prd_fallback(task_dir / "src" / "PRD.md")
            case.setdefault("title", title)
            case.setdefault("description", description)
        case["id"] = task_id
        case.update(metrics)
        cases.append(case)
    suite["cases"] = cases


# ---------------------------------------------------------------------------
# claw (Claw-Eval)
# ---------------------------------------------------------------------------

MEDIA_KIND = {
    ".mp4": "video",
    ".webm": "video",
    ".mov": "video",
    ".mkv": "video",
    ".mp3": "audio",
    ".wav": "audio",
    ".m4a": "audio",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".gif": "image",
    ".svg": "image",
    ".pdf": "doc",
    ".docx": "doc",
    ".xlsx": "doc",
    ".pptx": "doc",
    ".csv": "data",
    ".json": "data",
    ".db": "data",
    ".sql": "data",
    ".txt": "text",
    ".py": "code",
    ".html": "code",
}
INPUT_BASE = {"video": 20, "audio": 17, "image": 14, "doc": 12, "code": 8, "data": 6, "text": 6, "none": 2}
CATEGORY_DOMAIN = {
    "video_ocr": 1.0,
    "video_edit": 1.0,
    "doc_extraction": 1.0,
    "video_chart": 1.0,
    "video_webpage": 0.85,
    "multimodal_webpage": 0.85,
    "multimodal": 0.85,
    "doc_search": 0.85,
    "web_dev": 0.9,
    "video_qa": 0.8,
    "video_search": 0.8,
    "video_image": 0.8,
    "webpage_generation": 0.8,
    "coding": 0.7,
    "compliance": 0.65,
    "security": 0.65,
    "data_analysis": 0.65,
    "synthesis": 0.65,
    "workflow": 0.6,
    "ops": 0.6,
    "operations": 0.6,
    "finance": 0.6,
    "terminal": 0.6,
    "procurement": 0.55,
    "comprehension": 0.55,
    "user_agent": 0.55,
    "research": 0.5,
    "what": 0.5,
    "office_qa": 0.45,
    "knowledge": 0.45,
    "memory": 0.4,
    "safety": 0.4,
    "file_ops": 0.35,
    "communication": 0.3,
    "productivity": 0.3,
    "organization": 0.3,
    "content": 0.3,
    "rewriting": 0.3,
}
INTERACTION_BY_CATEGORY = {
    "multimodal_webpage": 14,
    "webpage_generation": 14,
    "web_dev": 14,
    "video_webpage": 14,
    "video_edit": 13,
    "coding": 13,
    "workflow": 10,
    "ops": 10,
    "operations": 10,
    "terminal": 10,
    "finance": 10,
    "compliance": 10,
    "security": 10,
    "procurement": 10,
    "data_analysis": 10,
    "multimodal": 10,
    "doc_extraction": 9,
    "doc_search": 9,
    "office_qa": 7,
    "research": 7,
    "knowledge": 7,
    "comprehension": 7,
    "synthesis": 7,
}
OUTPUT_BY_CATEGORY = {
    "multimodal_webpage": 14,
    "webpage_generation": 14,
    "web_dev": 14,
    "video_webpage": 14,
    "video_edit": 14,
    "coding": 14,
    "doc_extraction": 10,
    "doc_search": 10,
    "video_ocr": 10,
    "video_chart": 10,
    "workflow": 8,
    "ops": 8,
    "operations": 8,
    "terminal": 8,
    "finance": 8,
    "compliance": 8,
    "data_analysis": 8,
    "multimodal": 8,
    "video_qa": 6,
    "video_search": 6,
    "video_image": 6,
}


def claw_title(task_id: str) -> str:
    match = re.match(r"^[A-Za-z]+\d+(?:zh|en)?_(.+)$", str(task_id))
    slug = match.group(1) if match else re.sub(r"^[A-Za-z]+\d+", "", str(task_id)).lstrip("_")
    slug = slug.replace("_", " ").strip()
    if not slug:
        return str(task_id)
    return slug[0].upper() + slug[1:]


def claw_metrics(level: str, row: dict, dataset_root: Path) -> dict:
    task_id = str(row.get("task_id") or "")
    query = str(row.get("query") or "")
    fixtures = row.get("fixture") or []
    if not isinstance(fixtures, (list, tuple)):
        fixtures = [fixtures]
    fixtures = [str(item) for item in fixtures if item]

    total_bytes = 0
    kinds = set()
    for name in fixtures:
        path = dataset_root / task_id / name
        try:
            total_bytes += path.stat().st_size
        except OSError:
            pass
        kinds.add(MEDIA_KIND.get(Path(name).suffix.lower(), "none"))

    best_input = max((INPUT_BASE.get(kind, 2) for kind in kinds), default=INPUT_BASE["none"])
    size_bonus = min(5.0, 2 * math.log10(1 + total_bytes / 1e6)) if total_bytes else 0.0
    count_bonus = min(5.0, len(fixtures) * 0.8)
    input_score = min(25.0, best_input + size_bonus + count_bonus)

    instruction = min(20.0, len(query) / 1500 * 20)
    category = str(row.get("category") or "")
    interaction = 18.0 if level == "multi_turn" else float(INTERACTION_BY_CATEGORY.get(category, 4))
    domain = CATEGORY_DOMAIN.get(category, 0.5) * 20
    output = float(OUTPUT_BY_CATEGORY.get(category, 4))

    dimensions = {
        "instruction": instruction,
        "input": input_score,
        "interaction": interaction,
        "domain": domain,
        "output": output,
    }
    return {
        "title": claw_title(task_id),
        "description": compact(query, 320),
        "level": level,
        "language": str(row.get("language") or ""),
        "category": category,
        "complexity": complexity(sum(dimensions.values()), dimensions),
        "metrics": {
            "query_chars": len(query),
            "fixtures": len(fixtures),
            "fixture_bytes": total_bytes,
        },
    }


def update_claw(catalog: dict, claw_root: Path) -> None:
    suite = next((s for s in catalog.get("suites", []) if s.get("id") == "claw"), None)
    if suite is None:
        raise SystemExit("catalog has no claw suite")
    level_ids = [str(item.get("id")) for item in suite.get("levels", []) if item.get("id")]
    cases: List[dict] = []
    found_levels = set()
    for level in level_ids:
        matches = sorted(claw_root.glob(f"{level}-*-of-*.parquet"))
        if not matches:
            continue
        found_levels.add(level)
        index = 0
        for path in matches:
            for row in read_parquet(path):
                index += 1
                case = claw_metrics(level, row, claw_root)
                case["id"] = str(row.get("task_id") or f"{level}-{index:04d}")
                case["index"] = index
                cases.append(case)

    if not cases:
        print(f"warning: no claw parquet data under {claw_root}; keeping existing cases", file=sys.stderr)
        return

    cases.sort(key=lambda item: (LEVEL_ORDER.get(item["level"], 99), natural_key(item["id"])))
    suite["cases"] = cases
    for level in suite.get("levels", []):
        level_cases = [case for case in cases if case["level"] == level.get("id")]
        counts = Counter(case["complexity"]["level"] for case in level_cases)
        level["case_count"] = len(level_cases)
        level["complexity_counts"] = {
            label: counts.get(label, 0) for label in ("低", "中", "高", "超高")
        }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def build(catalog_path: Path, prdbench_root: Path, claw_root: Path) -> dict:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))

    aux_data: dict = {}
    aux_path = prdbench_root / "aux_data.json"
    if aux_path.exists():
        try:
            loaded = json.loads(aux_path.read_text(encoding="utf-8"))
            aux_data = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError) as exc:
            print(f"warning: cannot read {aux_path}: {exc}", file=sys.stderr)

    update_coding(catalog, prdbench_root, aux_data)
    update_claw(catalog, claw_root)

    catalog["version"] = 3
    catalog["complexity_model"] = COMPLEXITY_MODEL
    return catalog


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--prdbench", type=Path, default=AGENT_TEST_ROOT / "prdbench" / "PRDBench")
    parser.add_argument("--claw", type=Path, default=AGENT_TEST_ROOT / "claw-eval")
    parser.add_argument("--check", action="store_true", help="只检查目录文件是否为最新，不写入")
    args = parser.parse_args()

    if not args.catalog.exists():
        raise SystemExit(f"catalog not found: {args.catalog}")
    if not args.prdbench.is_dir():
        raise SystemExit(f"PRDBench data not found: {args.prdbench}")
    if not args.claw.is_dir():
        raise SystemExit(f"claw dataset not found: {args.claw}")

    catalog = build(args.catalog, args.prdbench, args.claw)
    rendered = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    current = args.catalog.read_text(encoding="utf-8")
    if args.check:
        if current != rendered:
            print(f"catalog is stale: {args.catalog}", file=sys.stderr)
            return 1
        print(f"catalog is up to date: {args.catalog}")
        return 0

    if current == rendered:
        print(f"catalog unchanged: {args.catalog}")
        return 0
    args.catalog.write_text(rendered, encoding="utf-8")
    coding = next(s for s in catalog["suites"] if s["id"] == "coding")
    claw = next(s for s in catalog["suites"] if s["id"] == "claw")
    print(f"wrote {args.catalog} (coding={len(coding.get('cases', []))}, claw={len(claw.get('cases', []))})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
