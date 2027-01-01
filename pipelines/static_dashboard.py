"""Build a static, chunked dashboard bundle from hand-analysis reports.

Run from the repository root with:
    python -m pipelines.static_dashboard
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

STATIC_DETAIL_COLUMNS = [
    "game_id",
    "hand_id",
    "round_num",
    "dealer_seat",
    "seat",
    "win_type",
    "winning_tile",
    "yaku_ids",
    "yaku_names",
    "yaku_han",
    "initial_hand",
    "final_closed_hand",
    "final_melds",
    "retained_tiles",
    "retained_tile_count",
    "removed_tile_count",
    "added_tile_count",
    "multiset_jaccard_similarity",
    "has_open_calls",
    "meld_count",
]


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(body)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _write_hand_chunk(path: Path, first_index: int, rows: list[list[Any]]) -> None:
    payload = {"first_index": first_index, "hands": rows}
    body = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            with gzip.GzipFile(
                fileobj=temporary_file,
                mode="wb",
                compresslevel=6,
                mtime=0,
            ) as compressed:
                compressed.write(body)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def export_static_dashboard(
    report_dir: Path,
    output_dir: Path,
    chunk_size: int = 10_000,
) -> dict[str, int]:
    """Write static assets, summary JSON, and compressed hand-data chunks."""
    if chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")

    report_paths = {
        "details": report_dir / "winning_hand_details.parquet",
        "hand_summary": report_dir / "hand_change_summary.parquet",
        "yaku_summary": report_dir / "yaku_combination_summary.parquet",
    }
    for path in report_paths.values():
        if not path.is_file():
            raise FileNotFoundError(path)

    details = pq.ParquetFile(report_paths["details"])
    missing_columns = set(STATIC_DETAIL_COLUMNS) - set(details.schema_arrow.names)
    if missing_columns:
        raise ValueError(
            f"{report_paths['details']} is missing required columns: "
            f"{', '.join(sorted(missing_columns))}"
        )

    total_winners = details.metadata.num_rows
    hand_structures = pq.read_table(report_paths["hand_summary"]).to_pylist()
    core_yaku = pq.read_table(
        report_paths["yaku_summary"],
        filters=[("combination_scope", "=", "core_yaku")],
    ).to_pylist()
    stats = {
        "total_winners": total_winners,
        "hand_structures": hand_structures,
        "top_core_yaku": sorted(
            core_yaku,
            key=lambda row: (-row["winner_count"], row["yaku_ids"]),
        )[:6],
    }

    dashboard_dir = Path(__file__).resolve().parents[1] / "dashboard"
    output_dir.mkdir(parents=True, exist_ok=True)
    index_source = (dashboard_dir / "index.html").read_text(encoding="utf-8")
    api_mode = '<meta name="dashboard-data-mode" content="api">'
    static_mode = '<meta name="dashboard-data-mode" content="static">'
    if index_source.count(api_mode) != 1:
        raise ValueError("dashboard/index.html must declare API data mode once")
    (output_dir / "index.html").write_text(
        index_source.replace(api_mode, static_mode, 1),
        encoding="utf-8",
    )
    for asset_name in ("app.js", "styles.css"):
        shutil.copyfile(dashboard_dir / asset_name, output_dir / asset_name)

    tiles_dir = output_dir / "tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(dashboard_dir / "tiles" / "README.md", tiles_dir / "README.md")
    for asset_path in (dashboard_dir / "tiles").glob("*.svg"):
        shutil.copyfile(asset_path, tiles_dir / asset_path.name)

    data_dir = output_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    chunk_count = (total_winners + chunk_size - 1) // chunk_size

    rows: list[list[Any]] = []
    first_index = 0
    chunk_index = 0
    for batch in details.iter_batches(
        columns=STATIC_DETAIL_COLUMNS,
        batch_size=chunk_size,
    ):
        for row in batch.to_pylist():
            rows.append([row[column] for column in STATIC_DETAIL_COLUMNS])
            if len(rows) == chunk_size:
                _write_hand_chunk(
                    data_dir / f"hands-{chunk_index:05d}.json.gz",
                    first_index,
                    rows,
                )
                first_index += len(rows)
                chunk_index += 1
                rows = []
    if rows:
        _write_hand_chunk(
            data_dir / f"hands-{chunk_index:05d}.json.gz",
            first_index,
            rows,
        )
        first_index += len(rows)
        chunk_index += 1

    if first_index != total_winners or chunk_index != chunk_count:
        raise ValueError(
            f"exported {first_index} of {total_winners} winner rows "
            f"across {chunk_index} of {chunk_count} chunks"
        )

    _write_json(data_dir / "stats.json", stats)
    _write_json(
        data_dir / "manifest.json",
        {
            "total_winners": total_winners,
            "chunk_size": chunk_size,
            "chunk_count": chunk_count,
            "fields": STATIC_DETAIL_COLUMNS,
        },
    )
    return {"winners": total_winners, "chunks": chunk_count}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build static dashboard files from hand-analysis Parquet reports."
    )
    parser.add_argument(
        "--reports",
        type=Path,
        default=Path("data/04_reporting"),
        help="Directory containing the hand-analysis report Parquet files.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("dist"),
        help="Static site output directory (default: dist).",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=10_000,
        help="Winner rows per compressed JSON file (default: 10000).",
    )
    args = parser.parse_args()

    counts = export_static_dashboard(args.reports, args.output, args.chunk_size)
    print(
        f"Built {args.output}: {counts['winners']:,} winning hands "
        f"in {counts['chunks']:,} data chunks"
    )


if __name__ == "__main__":
    main()
