"""Build dashboard-ready reports from the clean game Parquet tables.

Run from the repository root with:
    python -m pipelines.hand_analysis
"""

from __future__ import annotations

import argparse
import os
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from pipelines.xml_to_parquet import YAKU_NAMES

BONUS_YAKU_IDS = {52, 53, 54}
REPORT_SCHEMAS = {
    "winning_hand_details": pa.schema(
        [
            ("game_id", pa.string()),
            ("hand_id", pa.string()),
            ("round_num", pa.int32()),
            ("dealer_seat", pa.int8()),
            ("seat", pa.int8()),
            ("win_type", pa.string()),
            ("winning_tile", pa.string()),
            ("yaku_ids", pa.list_(pa.int16())),
            ("yaku_names", pa.list_(pa.string())),
            ("yaku_han", pa.list_(pa.int16())),
            ("yaku_combination", pa.string()),
            ("initial_hand", pa.list_(pa.string())),
            ("final_closed_hand", pa.list_(pa.string())),
            ("final_hand_tiles", pa.list_(pa.string())),
            (
                "final_melds",
                pa.list_(
                    pa.struct(
                        [
                            ("kind", pa.string()),
                            ("tiles", pa.list_(pa.string())),
                            ("called_tile", pa.string()),
                            ("source_seat", pa.int8()),
                        ]
                    )
                ),
            ),
            ("called_tiles", pa.list_(pa.string())),
            ("retained_tiles", pa.list_(pa.string())),
            ("removed_tiles", pa.list_(pa.string())),
            ("added_tiles", pa.list_(pa.string())),
            ("initial_tile_count", pa.int16()),
            ("final_tile_count", pa.int16()),
            ("retained_tile_count", pa.int16()),
            ("removed_tile_count", pa.int16()),
            ("added_tile_count", pa.int16()),
            ("multiset_jaccard_similarity", pa.float64()),
            ("has_open_calls", pa.bool_()),
            ("meld_count", pa.int8()),
        ]
    ),
    "yaku_combination_summary": pa.schema(
        [
            ("combination_scope", pa.string()),
            ("yaku_ids", pa.list_(pa.int16())),
            ("yaku_names", pa.list_(pa.string())),
            ("combination_label", pa.string()),
            ("winner_count", pa.int64()),
            ("winner_share", pa.float64()),
        ]
    ),
    "hand_change_summary": pa.schema(
        [
            ("hand_structure", pa.string()),
            ("winner_count", pa.int64()),
            ("winner_share", pa.float64()),
            ("mean_initial_tile_count", pa.float64()),
            ("mean_final_tile_count", pa.float64()),
            ("mean_retained_tile_count", pa.float64()),
            ("mean_removed_tile_count", pa.float64()),
            ("mean_added_tile_count", pa.float64()),
            ("mean_multiset_jaccard_similarity", pa.float64()),
        ]
    ),
    "tile_change_summary": pa.schema(
        [
            ("hand_structure", pa.string()),
            ("change_type", pa.string()),
            ("tile", pa.string()),
            ("winning_hand_count", pa.int64()),
            ("tile_copy_count", pa.int64()),
            ("winner_share", pa.float64()),
        ]
    ),
}


def _tile_sort_key(tile: str) -> tuple[int, int, int]:
    red = tile.endswith("0")
    base = tile[:-1] if red else tile
    if len(base) < 2 or base[-1] not in "mpsz":
        raise ValueError(f"invalid tile name: {tile!r}")
    try:
        number = int(base[:-1])
    except ValueError as exc:
        raise ValueError(f"invalid tile name: {tile!r}") from exc
    suit_order = {"m": 0, "p": 1, "s": 2, "z": 3}[base[-1]]
    return suit_order, number, int(red)


def _tile_family(tile: str) -> str:
    return tile.removesuffix("0")


def _parse_meld(raw_meld: str) -> dict[str, Any]:
    sections = raw_meld.split(";")
    kind, separator, raw_tiles = sections[0].partition(":")
    if not separator or kind not in {"chi", "pon", "kan", "kakan", "ankan"}:
        raise ValueError(f"invalid meld: {raw_meld!r}")

    tiles = raw_tiles.split(",")
    expected_tile_counts = {"chi": 3, "pon": 3, "kan": 4, "kakan": 4, "ankan": 4}
    if len(tiles) != expected_tile_counts[kind]:
        raise ValueError(f"{kind} meld must contain {expected_tile_counts[kind]} tiles")
    for tile in tiles:
        _tile_sort_key(tile)

    metadata: dict[str, str] = {}
    for section in sections[1:]:
        name, separator, value = section.partition("=")
        if not separator or name in metadata:
            raise ValueError(f"invalid meld metadata: {raw_meld!r}")
        metadata[name] = value
    if set(metadata) - {"called", "from"}:
        raise ValueError(f"unknown meld metadata: {raw_meld!r}")

    called_tile = metadata.get("called")
    if called_tile is not None and called_tile not in tiles:
        raise ValueError(f"called tile is not part of meld: {raw_meld!r}")
    source_seat = None
    if "from" in metadata:
        try:
            source_seat = int(metadata["from"])
        except ValueError as exc:
            raise ValueError(f"invalid meld source seat: {raw_meld!r}") from exc
        if source_seat not in range(4):
            raise ValueError(f"meld source seat outside 0..3: {raw_meld!r}")

    return {
        "kind": kind,
        "tiles": tiles,
        "called_tile": called_tile,
        "source_seat": source_seat,
    }


def _final_melds(raw_melds: list[str]) -> list[dict[str, Any]]:
    melds: list[dict[str, Any]] = []
    for raw_meld in raw_melds:
        meld = _parse_meld(raw_meld)
        if meld["kind"] == "kakan":
            tile_family = Counter(_tile_family(tile) for tile in meld["tiles"])
            for index in range(len(melds) - 1, -1, -1):
                previous = melds[index]
                if previous["kind"] == "pon" and Counter(
                    _tile_family(tile) for tile in previous["tiles"]
                ) == Counter({tile: 3 for tile in tile_family}):
                    melds[index] = meld
                    break
            else:
                melds.append(meld)
        else:
            melds.append(meld)
    return melds


def _compare_hands(
    initial_hand: list[str],
    final_closed_hand: list[str],
    raw_melds: list[str],
) -> dict[str, Any]:
    melds = _final_melds(raw_melds)
    final_hand_tiles = sorted(
        final_closed_hand + [tile for meld in melds for tile in meld["tiles"]],
        key=_tile_sort_key,
    )
    initial_counts = Counter(initial_hand)
    final_counts = Counter(final_hand_tiles)
    retained = initial_counts & final_counts
    removed = initial_counts - final_counts
    added = final_counts - initial_counts
    retained_tiles = sorted(retained.elements(), key=_tile_sort_key)
    removed_tiles = sorted(removed.elements(), key=_tile_sort_key)
    added_tiles = sorted(added.elements(), key=_tile_sort_key)
    union_count = sum((initial_counts | final_counts).values())
    has_open_calls = any(meld["kind"] != "ankan" for meld in melds)

    return {
        "final_hand_tiles": final_hand_tiles,
        "final_melds": melds,
        "called_tiles": sorted(
            (
                meld["called_tile"]
                for meld in melds
                if meld["called_tile"] is not None
            ),
            key=_tile_sort_key,
        ),
        "retained_tiles": retained_tiles,
        "removed_tiles": removed_tiles,
        "added_tiles": added_tiles,
        "retained_tile_count": len(retained_tiles),
        "removed_tile_count": len(removed_tiles),
        "added_tile_count": len(added_tiles),
        "multiset_jaccard_similarity": (
            len(retained_tiles) / union_count if union_count else 1.0
        ),
        "has_open_calls": has_open_calls,
        "meld_count": len(melds),
    }


def _iter_yaku_by_hand(
    parquet_path: Path,
    batch_size: int,
    all_combinations: Counter[tuple[int, ...]],
    core_combinations: Counter[tuple[int, ...]],
) -> Iterator[tuple[str, dict[int, list[tuple[int, str, int]]]]]:
    parquet = pq.ParquetFile(parquet_path)
    current_hand_id: str | None = None
    current_seat: int | None = None
    seat_yaku: list[tuple[int, str, int]] = []
    hand_yaku: dict[int, list[tuple[int, str, int]]] = {}

    def finish_seat() -> None:
        if current_seat is not None:
            if current_seat in hand_yaku:
                raise ValueError(
                    f"duplicate yaku group for hand {current_hand_id}, seat {current_seat}"
                )
            hand_yaku[current_seat] = sorted(seat_yaku)

    def finish_hand() -> None:
        for entries in hand_yaku.values():
            ids = tuple(entry[0] for entry in entries)
            all_combinations[ids] += 1
            core_ids = tuple(yaku_id for yaku_id in ids if yaku_id not in BONUS_YAKU_IDS)
            core_combinations[core_ids] += 1

    for batch in parquet.iter_batches(
        columns=["hand_id", "winner_seat", "yaku_id", "yaku_name", "han"],
        batch_size=batch_size,
    ):
        for row in batch.to_pylist():
            hand_id = row["hand_id"]
            seat = row["winner_seat"]
            if current_hand_id != hand_id:
                finish_seat()
                if current_hand_id is not None:
                    finish_hand()
                    yield current_hand_id, hand_yaku
                current_hand_id = hand_id
                current_seat = None
                hand_yaku = {}
            if current_seat != seat:
                finish_seat()
                current_seat = seat
                seat_yaku = []
            seat_yaku.append(
                (row["yaku_id"], row["yaku_name"], row["han"])
            )

    finish_seat()
    if current_hand_id is not None:
        finish_hand()
        yield current_hand_id, hand_yaku


def _iter_winner_hands(
    parquet_path: Path,
    batch_size: int,
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    scanner = ds.dataset(parquet_path).scanner(
        columns=[
            "game_id",
            "hand_id",
            "seat",
            "win_type",
            "winning_tile",
            "initial_hand",
            "final_closed_hand",
            "open_melds",
        ],
        filter=ds.field("is_winner") == True,
        batch_size=batch_size,
    )
    current_hand_id: str | None = None
    hand_rows: list[dict[str, Any]] = []
    for batch in scanner.to_batches():
        for row in batch.to_pylist():
            hand_id = row["hand_id"]
            if current_hand_id != hand_id:
                if current_hand_id is not None:
                    yield current_hand_id, hand_rows
                current_hand_id = hand_id
                hand_rows = []
            hand_rows.append(row)
    if current_hand_id is not None:
        yield current_hand_id, hand_rows


def _iter_hand_metadata(
    parquet_path: Path,
    batch_size: int,
) -> Iterator[dict[str, Any]]:
    parquet = pq.ParquetFile(parquet_path)
    columns = ["hand_id", "round_num", "dealer_seat"]
    missing_columns = set(columns) - set(parquet.schema_arrow.names)
    if missing_columns:
        raise ValueError(
            f"{parquet_path} is missing required columns: "
            f"{', '.join(sorted(missing_columns))}"
        )

    for batch in parquet.iter_batches(columns=columns, batch_size=batch_size):
        yield from batch.to_pylist()


def _make_yaku_summary(
    all_combinations: Counter[tuple[int, ...]],
    core_combinations: Counter[tuple[int, ...]],
    winner_count: int,
) -> list[dict[str, Any]]:
    rows = []
    for scope, combinations in (
        ("all_yaku", all_combinations),
        ("core_yaku", core_combinations),
    ):
        for ids, count in combinations.items():
            names = [YAKU_NAMES[yaku_id] for yaku_id in ids]
            label = " + ".join(
                f"{name} [{yaku_id}]" for name, yaku_id in zip(names, ids)
            )
            rows.append(
                {
                    "combination_scope": scope,
                    "yaku_ids": list(ids),
                    "yaku_names": names,
                    "combination_label": label,
                    "winner_count": count,
                    "winner_share": count / winner_count if winner_count else 0.0,
                }
            )
    rows.sort(
        key=lambda row: (
            row["combination_scope"],
            -row["winner_count"],
            row["yaku_ids"],
        )
    )
    return rows


def _make_change_summaries(
    cohort_stats: dict[str, dict[str, Any]],
    tile_stats: dict[tuple[str, str, str], list[int]],
    winner_count: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    hand_rows = []
    for structure, stats in cohort_stats.items():
        count = stats["winner_count"]
        if not count:
            continue
        hand_rows.append(
            {
                "hand_structure": structure,
                "winner_count": count,
                "winner_share": count / winner_count,
                "mean_initial_tile_count": stats["initial"] / count,
                "mean_final_tile_count": stats["final"] / count,
                "mean_retained_tile_count": stats["retained"] / count,
                "mean_removed_tile_count": stats["removed"] / count,
                "mean_added_tile_count": stats["added"] / count,
                "mean_multiset_jaccard_similarity": stats["similarity"] / count,
            }
        )

    tile_rows = []
    for (structure, change_type, tile), (winning_hands, copies) in sorted(
        tile_stats.items()
    ):
        cohort_count = cohort_stats[structure]["winner_count"]
        tile_rows.append(
            {
                "hand_structure": structure,
                "change_type": change_type,
                "tile": tile,
                "winning_hand_count": winning_hands,
                "tile_copy_count": copies,
                "winner_share": winning_hands / cohort_count,
            }
        )
    return hand_rows, tile_rows


def export_hand_analysis(
    input_dir: Path,
    output_dir: Path,
    batch_size: int = 50_000,
) -> dict[str, int]:
    """Create per-winner dashboard data and aggregated analysis tables."""
    if batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    input_files = {
        "hands": input_dir / "hands.parquet",
        "hand_results": input_dir / "hand_results.parquet",
        "hand_yaku": input_dir / "hand_yaku.parquet",
    }
    for path in input_files.values():
        if not path.is_file():
            raise FileNotFoundError(path)

    output_dir.mkdir(parents=True, exist_ok=True)
    temporary_paths: dict[str, Path] = {}
    for table_name in REPORT_SCHEMAS:
        with tempfile.NamedTemporaryFile(
            prefix=f".{table_name}.",
            suffix=".tmp",
            dir=output_dir,
            delete=False,
        ) as temporary_file:
            temporary_paths[table_name] = Path(temporary_file.name)

    all_combinations: Counter[tuple[int, ...]] = Counter()
    core_combinations: Counter[tuple[int, ...]] = Counter()
    cohort_stats = {
        structure: {
            "winner_count": 0,
            "initial": 0,
            "final": 0,
            "retained": 0,
            "removed": 0,
            "added": 0,
            "similarity": 0.0,
        }
        for structure in ("all", "closed", "open")
    }
    tile_stats: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    row_counts = {table_name: 0 for table_name in REPORT_SCHEMAS}
    winner_count = 0
    detail_buffer: list[dict[str, Any]] = []

    try:
        with ExitStack() as stack:
            details_writer = stack.enter_context(
                pq.ParquetWriter(
                    temporary_paths["winning_hand_details"],
                    REPORT_SCHEMAS["winning_hand_details"],
                    compression="zstd",
                )
            )
            yaku_hands = iter(
                _iter_yaku_by_hand(
                    input_files["hand_yaku"],
                    batch_size,
                    all_combinations,
                    core_combinations,
                )
            )
            current_yaku = next(yaku_hands, None)
            hand_metadata = iter(
                _iter_hand_metadata(input_files["hands"], batch_size)
            )
            current_hand_metadata = next(hand_metadata, None)

            for hand_id, winner_rows in _iter_winner_hands(
                input_files["hand_results"], batch_size
            ):
                while (
                    current_hand_metadata is not None
                    and current_hand_metadata["hand_id"] != hand_id
                ):
                    current_hand_metadata = next(hand_metadata, None)
                if current_hand_metadata is None:
                    raise ValueError(f"hand {hand_id} has no matching metadata")
                hand = current_hand_metadata
                current_hand_metadata = next(hand_metadata, None)

                while current_yaku is not None and current_yaku[0] < hand_id:
                    raise ValueError(
                        f"yaku records have no matching winning hand result: {current_yaku[0]}"
                    )
                if current_yaku is None or current_yaku[0] != hand_id:
                    raise ValueError(f"winning hand {hand_id} has no yaku records")
                yaku_by_seat = current_yaku[1]
                winner_seats = {row["seat"] for row in winner_rows}
                if winner_seats != set(yaku_by_seat):
                    raise ValueError(
                        f"yaku seats do not match winning seats for hand {hand_id}"
                    )

                for row in winner_rows:
                    initial_hand = row["initial_hand"]
                    final_closed_hand = row["final_closed_hand"]
                    if initial_hand is None or final_closed_hand is None:
                        raise ValueError(
                            f"winning hand {hand_id}, seat {row['seat']} is missing tile data"
                        )

                    comparison = _compare_hands(
                        initial_hand,
                        final_closed_hand,
                        row["open_melds"] or [],
                    )
                    yaku_entries = yaku_by_seat[row["seat"]]
                    ids = [entry[0] for entry in yaku_entries]
                    names = [entry[1] for entry in yaku_entries]
                    han = [entry[2] for entry in yaku_entries]
                    detail = {
                        "game_id": row["game_id"],
                        "hand_id": hand_id,
                        "round_num": hand["round_num"],
                        "dealer_seat": hand["dealer_seat"],
                        "seat": row["seat"],
                        "win_type": row["win_type"],
                        "winning_tile": row["winning_tile"],
                        "yaku_ids": ids,
                        "yaku_names": names,
                        "yaku_han": han,
                        "yaku_combination": " + ".join(
                            f"{name} [{yaku_id}]"
                            for name, yaku_id in zip(names, ids)
                        ),
                        "initial_hand": initial_hand,
                        "final_closed_hand": final_closed_hand,
                        "final_hand_tiles": comparison["final_hand_tiles"],
                        "final_melds": comparison["final_melds"],
                        "called_tiles": comparison["called_tiles"],
                        "retained_tiles": comparison["retained_tiles"],
                        "removed_tiles": comparison["removed_tiles"],
                        "added_tiles": comparison["added_tiles"],
                        "initial_tile_count": len(initial_hand),
                        "final_tile_count": len(comparison["final_hand_tiles"]),
                        "retained_tile_count": comparison["retained_tile_count"],
                        "removed_tile_count": comparison["removed_tile_count"],
                        "added_tile_count": comparison["added_tile_count"],
                        "multiset_jaccard_similarity": comparison[
                            "multiset_jaccard_similarity"
                        ],
                        "has_open_calls": comparison["has_open_calls"],
                        "meld_count": comparison["meld_count"],
                    }
                    detail_buffer.append(detail)
                    winner_count += 1

                    structure = "open" if comparison["has_open_calls"] else "closed"
                    for cohort in ("all", structure):
                        stats = cohort_stats[cohort]
                        stats["winner_count"] += 1
                        stats["initial"] += detail["initial_tile_count"]
                        stats["final"] += detail["final_tile_count"]
                        stats["retained"] += detail["retained_tile_count"]
                        stats["removed"] += detail["removed_tile_count"]
                        stats["added"] += detail["added_tile_count"]
                        stats["similarity"] += detail[
                            "multiset_jaccard_similarity"
                        ]

                    tile_groups = (
                        ("retained", comparison["retained_tiles"]),
                        ("removed", comparison["removed_tiles"]),
                        ("added", comparison["added_tiles"]),
                    )
                    for cohort in ("all", structure):
                        for change_type, tiles in tile_groups:
                            for tile, copies in Counter(tiles).items():
                                tile_count = tile_stats[(cohort, change_type, tile)]
                                tile_count[0] += 1
                                tile_count[1] += copies

                    if len(detail_buffer) >= batch_size:
                        table = pa.Table.from_pylist(
                            detail_buffer,
                            schema=REPORT_SCHEMAS["winning_hand_details"],
                        )
                        details_writer.write_table(table)
                        row_counts["winning_hand_details"] += len(detail_buffer)
                        detail_buffer.clear()

                current_yaku = next(yaku_hands, None)

            if current_yaku is not None:
                raise ValueError(
                    f"yaku records have no matching winning hand result: {current_yaku[0]}"
                )

            if detail_buffer:
                table = pa.Table.from_pylist(
                    detail_buffer,
                    schema=REPORT_SCHEMAS["winning_hand_details"],
                )
                details_writer.write_table(table)
                row_counts["winning_hand_details"] += len(detail_buffer)
                detail_buffer.clear()

        summary_rows = _make_yaku_summary(
            all_combinations,
            core_combinations,
            winner_count,
        )
        hand_rows, tile_rows = _make_change_summaries(
            cohort_stats,
            tile_stats,
            winner_count,
        )
        for table_name, rows in (
            ("yaku_combination_summary", summary_rows),
            ("hand_change_summary", hand_rows),
            ("tile_change_summary", tile_rows),
        ):
            table = pa.Table.from_pylist(rows, schema=REPORT_SCHEMAS[table_name])
            pq.write_table(
                table,
                temporary_paths[table_name],
                compression="zstd",
            )
            row_counts[table_name] = len(rows)

        for table_name, temporary_path in temporary_paths.items():
            os.replace(temporary_path, output_dir / f"{table_name}.parquet")
        return row_counts
    finally:
        for temporary_path in temporary_paths.values():
            temporary_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build dashboard-ready hand analysis Parquet tables."
    )
    parser.add_argument(
        "input_dir",
        nargs="?",
        type=Path,
        default=Path("data/03_primary"),
        help="Directory containing hand_results.parquet and hand_yaku.parquet",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("data/04_reporting"),
        help="Output directory (default: data/04_reporting)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50_000,
        help="Rows per processing batch (default: 50000)",
    )
    args = parser.parse_args()

    row_counts = export_hand_analysis(args.input_dir, args.output, args.batch_size)
    for table_name, count in row_counts.items():
        print(f"{args.output / f'{table_name}.parquet'}: {count:,} rows")


if __name__ == "__main__":
    main()
