#!/usr/bin/env python3
"""Export Mini-Muse SFT tool-calling trajectories to standard training JSONL.

Examples:
    # View current collected trajectory statistics
    python backend/scripts/export_sft_dataset.py --stats

    # Export OpenAI / Unsloth / TRL ChatML tool-calling JSONL (default)
    python backend/scripts/export_sft_dataset.py --format openai --out data/sft_openai.jsonl

    # Export LLaMA-Factory ShareGPT format, tool-using trajectories only, 90/10 train/val split
    python backend/scripts/export_sft_dataset.py --format sharegpt --only-with-tools --val-ratio 0.1 --out data/sft_sharegpt.jsonl

    # Exclude specific weak models and include reasoning traces
    python backend/scripts/export_sft_dataset.py --exclude-model qwen3.5:9b --include-reasoning --out data/sft_teacher.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.sft_logger import export_sft_records, get_sft_logs_dir, get_sft_stats  # noqa: E402


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="导出 Mini-Muse SFT 多轮工具调用轨迹为标准训练数据集（OpenAI / ShareGPT JSONL）"
    )
    parser.add_argument(
        "--logs-dir",
        type=Path,
        default=None,
        help=f"原始轨迹目录（默认: {get_sft_logs_dir()}）",
    )
    parser.add_argument(
        "--format",
        choices=("openai", "sharegpt"),
        default="openai",
        help="导出格式：openai（OpenAI/Unsloth/TRL 标准）或 sharegpt（LLaMA-Factory 标准）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="输出 JSONL 文件路径（使用 --stats 时可不填）",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="仅打印当前采集的轨迹统计摘要，不写入导出文件",
    )
    parser.add_argument(
        "--include-failed",
        action="store_true",
        help="包含执行失败或待审批的轨迹（默认仅导出 status=succeeded）",
    )
    parser.add_argument(
        "--only-with-tools",
        action="store_true",
        help="仅导出至少发生过 1 次工具调用的轨迹",
    )
    parser.add_argument(
        "--min-tool-calls",
        type=int,
        default=0,
        help="最少工具调用次数过滤（默认 0）",
    )
    parser.add_argument(
        "--include-model",
        action="append",
        default=[],
        help="仅保留指定模型生成的轨迹（可多次传入）",
    )
    parser.add_argument(
        "--exclude-model",
        action="append",
        default=[],
        help="排除指定模型生成的轨迹（可多次传入，例如 --exclude-model qwen3.5:9b）",
    )
    parser.add_argument(
        "--include-reasoning",
        action="store_true",
        help="保留模型思考过程（OpenAI 格式为 reasoning_content，ShareGPT 为 <think> 包裹）",
    )
    parser.add_argument(
        "--include-metadata",
        action="store_true",
        help="在每条样本中附带 metadata（trajectory_id / model / recorded_at 等）",
    )
    parser.add_argument(
        "--no-dedup",
        action="store_true",
        help="关闭基于消息指纹的去重",
    )
    parser.add_argument(
        "--val-ratio",
        type=float,
        default=0.0,
        help="可选验证集切分比例（例如 0.1 将额外生成 <stem>_val.jsonl）",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="验证集切分随机种子（默认 42）",
    )

    args = parser.parse_args()
    logs_dir = args.logs_dir.resolve() if args.logs_dir else get_sft_logs_dir()
    stats = get_sft_stats(logs_dir)

    if args.stats:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    if args.out is None:
        parser.error("请指定 --out <输出路径>，或使用 --stats 查看统计信息。")

    records = export_sft_records(
        logs_dir=logs_dir,
        fmt=args.format,
        only_succeeded=not args.include_failed,
        only_with_tools=args.only_with_tools,
        min_tool_calls=max(0, args.min_tool_calls),
        include_models=set(args.include_model) if args.include_model else None,
        exclude_models=set(args.exclude_model) if args.exclude_model else None,
        include_reasoning=args.include_reasoning,
        include_metadata=args.include_metadata,
        dedup=not args.no_dedup,
    )

    if args.val_ratio > 0.0 and len(records) >= 2:
        if not (0.0 < args.val_ratio < 0.5):
            parser.error("--val-ratio 需在 (0, 0.5) 之间")
        shuffled = list(records)
        random.Random(args.seed).shuffle(shuffled)
        val_count = max(1, int(round(len(shuffled) * args.val_ratio)))
        val_rows = shuffled[:val_count]
        train_rows = shuffled[val_count:]
        val_path = args.out.with_name(f"{args.out.stem}_val{args.out.suffix or '.jsonl'}")
        _write_jsonl(args.out, train_rows)
        _write_jsonl(val_path, val_rows)
        print(
            f"导出完成（format={args.format}）：训练集 {len(train_rows)} 条 -> {args.out}；"
            f"验证集 {len(val_rows)} 条 -> {val_path}"
        )
    else:
        _write_jsonl(args.out, records)
        print(f"导出完成（format={args.format}）：共 {len(records)} 条 -> {args.out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
