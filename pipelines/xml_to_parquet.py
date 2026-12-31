"""Parse Tenhou XML logs from merged.db into clean Parquet tables.

Run from the repository root with:
    python -m pipelines.xml_to_parquet
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pyarrow as pa
import pyarrow.parquet as pq

from pipelines.extract_logs import decompress_log_content


TABLE_SCHEMAS = {
    "games": pa.schema(
        [
            ("game_id", pa.string()),
            ("lobby_type", pa.int32()),
            ("lobby_num", pa.int32()),
            ("total_hands", pa.int32()),
        ]
    ),
    "game_players": pa.schema(
        [
            ("game_id", pa.string()),
            ("seat", pa.int8()),
            ("player_name", pa.string()),
            ("dan", pa.int16()),
            ("rate", pa.float64()),
            ("sex", pa.string()),
            ("final_score", pa.int32()),
            ("uma", pa.float64()),
            ("placement", pa.int8()),
        ]
    ),
    "hands": pa.schema(
        [
            ("hand_id", pa.string()),
            ("game_id", pa.string()),
            ("hand_index", pa.int32()),
            ("round_num", pa.int32()),
            ("honba", pa.int32()),
            ("riichi_sticks", pa.int32()),
            ("dealer_seat", pa.int8()),
            ("dora_indicator", pa.string()),
            ("outcome_type", pa.string()),
            ("draw_type", pa.string()),
            ("is_double_ron", pa.bool_()),
        ]
    ),
    "hand_results": pa.schema(
        [
            ("hand_id", pa.string()),
            ("game_id", pa.string()),
            ("seat", pa.int8()),
            ("is_dealer", pa.bool_()),
            ("start_score", pa.int32()),
            ("score_delta", pa.int32()),
            ("declared_riichi", pa.bool_()),
            ("is_tenpai", pa.bool_()),
            ("is_winner", pa.bool_()),
            ("win_type", pa.string()),
            ("dealt_in", pa.bool_()),
            ("fu", pa.int16()),
            ("hand_points", pa.int32()),
            ("limit_tier", pa.string()),
            ("initial_hand", pa.list_(pa.string())),
            ("final_closed_hand", pa.list_(pa.string())),
            ("open_melds", pa.list_(pa.string())),
            ("winning_tile", pa.string()),
        ]
    ),
    "hand_yaku": pa.schema(
        [
            ("hand_id", pa.string()),
            ("winner_seat", pa.int8()),
            ("yaku_id", pa.int16()),
            ("yaku_name", pa.string()),
            ("han", pa.int16()),
        ]
    ),
}


YAKU_NAMES = {
    0: "tsumo",
    1: "riichi",
    2: "ippatsu",
    3: "chankan",
    4: "rinshan",
    5: "haitei",
    6: "houtei",
    7: "pinfu",
    8: "tanyao",
    9: "ippeiko",
    **{yaku_id: "fanpai" for yaku_id in range(10, 18)},
    **{yaku_id: "yakuhai" for yaku_id in range(18, 21)},
    21: "daburi",
    22: "chiitoi",
    23: "chanta",
    24: "itsuu",
    25: "sanshokudoujin",
    26: "sanshokudou",
    27: "sankantsu",
    28: "toitoi",
    29: "sanankou",
    30: "shousangen",
    31: "honrouto",
    32: "ryanpeikou",
    33: "junchan",
    34: "honitsu",
    35: "chinitsu",
    36: "renhou",
    37: "tenhou",
    38: "chihou",
    39: "daisangen",
    40: "suuankou",
    41: "suuankou",
    42: "tsuiisou",
    43: "ryuuiisou",
    44: "chinrouto",
    45: "chuurenpooto",
    46: "chuurenpooto",
    47: "kokushi",
    48: "kokushi",
    49: "daisuushi",
    50: "shousuushi",
    51: "suukantsu",
    52: "dora",
    53: "uradora",
    54: "akadora",
}


class LogParseError(ValueError):
    """Raised when a game log does not contain the expected Tenhou fields."""


def _csv_values(raw: str | None, field: str, expected: int | None = None) -> list[str]:
    if raw is None:
        raise LogParseError(f"missing {field}")
    values = raw.split(",")
    if expected is not None and len(values) != expected:
        raise LogParseError(f"{field} must have {expected} comma-separated values")
    if any(value == "" for value in values):
        raise LogParseError(f"{field} contains an empty value")
    return values


def _required_int(element: ET.Element, attribute: str) -> int:
    raw = element.get(attribute)
    if raw is None:
        raise LogParseError(f"<{element.tag}> is missing {attribute}")
    try:
        return int(raw)
    except ValueError as exc:
        raise LogParseError(f"<{element.tag}> has invalid {attribute}={raw!r}") from exc


def _tile_name(tile_id: int) -> str:
    if not 0 <= tile_id < 136:
        raise LogParseError(f"tile id outside 0..135: {tile_id}")
    red_tiles = {16: "5m0", 52: "5p0", 88: "5s0"}
    if tile_id in red_tiles:
        return red_tiles[tile_id]
    tile_type = tile_id // 4
    if tile_type < 9:
        return f"{tile_type + 1}m"
    if tile_type < 18:
        return f"{tile_type - 8}p"
    if tile_type < 27:
        return f"{tile_type - 17}s"
    return f"{tile_type - 26}z"


def _tile_sort_key(tile_id: int) -> tuple[int, int, int]:
    return (tile_id // 4, int(tile_id in (16, 52, 88)), tile_id)


def _parse_tile_ids(raw: str | None, field: str, expected: int | None = None) -> list[str]:
    values = _csv_values(raw, field, expected)
    try:
        tile_ids = [int(value) for value in values]
    except ValueError as exc:
        raise LogParseError(f"invalid {field} tile ids") from exc
    for tile_id in tile_ids:
        if not 0 <= tile_id < 136:
            raise LogParseError(f"{field} tile id outside 0..135: {tile_id}")
    return [_tile_name(tile_id) for tile_id in sorted(tile_ids, key=_tile_sort_key)]


def _decode_meld(raw_meld: str, actor_seat: int) -> tuple[str, int | None]:
    try:
        meld = int(raw_meld)
    except ValueError as exc:
        raise LogParseError(f"invalid meld value: {raw_meld!r}") from exc

    relative_source = meld & 0x3
    source_seat = (actor_seat + relative_source) % 4 if relative_source else None
    if meld & 0x4:
        base_and_called = meld >> 10
        called_index = base_and_called % 3
        base_code = base_and_called // 3
        if not 0 <= base_code < 21:
            raise LogParseError(f"invalid chi base in meld {meld}")
        base_tile = (base_code // 7) * 9 + base_code % 7
        tile_ids = [
            (base_tile + index) * 4 + ((meld >> (3 + index * 2)) & 0x3)
            for index in range(3)
        ]
        kind = "chi"
    elif meld & 0x18:
        base_and_called = meld >> 9
        called_index = base_and_called % 3
        base_tile = base_and_called // 3
        if not 0 <= base_tile < 34:
            raise LogParseError(f"invalid pon base in meld {meld}")
        extra_copy = (meld >> 5) & 0x3
        pon_tiles = [
            base_tile * 4 + copy for copy in range(4) if copy != extra_copy
        ]
        called_tile_id = pon_tiles[called_index]
        if meld & 0x10:
            tile_ids = [base_tile * 4 + copy for copy in range(4)]
            kind = "kakan"
        else:
            tile_ids = pon_tiles
            kind = "pon"
    else:
        base_and_called = meld >> 8
        called_index = base_and_called % 4
        base_tile = base_and_called // 4
        if not 0 <= base_tile < 34:
            raise LogParseError(f"invalid kan base in meld {meld}")
        tile_ids = [base_tile * 4 + copy for copy in range(4)]
        kind = "ankan" if source_seat is None else "kan"

    if kind != "ankan" and not (meld & 0x18):
        called_tile_id = tile_ids[called_index]
    elif meld & 0x4:
        called_tile_id = tile_ids[called_index]

    description = f"{kind}:{','.join(_tile_name(tile_id) for tile_id in tile_ids)}"
    if source_seat is not None:
        description += f";called={_tile_name(called_tile_id)};from={source_seat}"
    return description, source_seat


def _parse_yaku(raw: str | None, yakuman_raw: str | None) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    if raw is not None:
        values = _csv_values(raw, "yaku")
        if len(values) % 2:
            raise LogParseError("yaku must contain id/han pairs")
        try:
            pairs.extend(
                (int(values[index]), int(values[index + 1]))
                for index in range(0, len(values), 2)
            )
        except ValueError as exc:
            raise LogParseError(f"invalid yaku values: {raw!r}") from exc
    if yakuman_raw is not None:
        try:
            pairs.extend(
                (int(value), 13)
                for value in _csv_values(yakuman_raw, "yakuman")
            )
        except ValueError as exc:
            raise LogParseError(f"invalid yakuman values: {yakuman_raw!r}") from exc
    if not pairs:
        raise LogParseError("<AGARI> is missing yaku and yakuman")
    if any(yaku_id not in YAKU_NAMES for yaku_id, _ in pairs):
        unknown = sorted({yaku_id for yaku_id, _ in pairs if yaku_id not in YAKU_NAMES})
        raise LogParseError(f"unmapped yaku ids: {unknown}")
    return pairs


def _limit_tier(fu: int, yaku: list[tuple[int, int]]) -> str:
    if any(36 <= yaku_id <= 51 for yaku_id, _ in yaku):
        return "Yakuman"
    han = sum(13 if 36 <= yaku_id <= 51 else value for yaku_id, value in yaku)
    if han >= 13:
        return "Yakuman"
    if han >= 11:
        return "Sanbaiman"
    if han >= 8:
        return "Baiman"
    if han >= 6:
        return "Haneman"
    if han >= 5 or fu * (2 ** (han + 2)) >= 2000:
        return "Mangan"
    return "No limit"


def _parse_owari(root: ET.Element) -> list[tuple[int, float]]:
    owari = next((element.get("owari") for element in reversed(root) if element.get("owari")), None)
    values = _csv_values(owari, "owari", expected=8)
    try:
        result = []
        for index in range(0, 8, 2):
            score = Decimal(values[index])
            uma = Decimal(values[index + 1])
            if not score.is_finite() or not uma.is_finite():
                raise InvalidOperation
            result.append((int(score * 100), float(uma)))
        return result
    except (InvalidOperation, ValueError) as exc:
        raise LogParseError(f"invalid owari values: {owari!r}") from exc


def parse_game(game_id: str, xml_content: bytes) -> dict[str, list[dict[str, Any]]]:
    """Parse one decompressed game XML document into output-table records."""
    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError as exc:
        raise LogParseError(f"invalid XML: {exc}") from exc
    if root.tag != "mjloggm":
        raise LogParseError(f"expected <mjloggm> root, found <{root.tag}>")

    go = root.find("GO")
    players = root.find("UN")
    if go is None or players is None:
        raise LogParseError("game must contain <GO> and <UN>")

    lobby_type = _required_int(go, "type")
    lobby_num = _required_int(go, "lobby")
    names = [unquote(value) for value in _csv_values(",".join(players.get(f"n{seat}", "") for seat in range(4)), "player names", 4)]
    dans = [int(value) for value in _csv_values(players.get("dan"), "dan", 4)]
    rates = [float(value) for value in _csv_values(players.get("rate"), "rate", 4)]
    sexes = _csv_values(players.get("sx"), "sx", 4)
    final_scores = _parse_owari(root)

    standings = sorted(
        range(4),
        key=lambda seat: (final_scores[seat][0] / 100 + final_scores[seat][1], -seat),
        reverse=True,
    )
    placements = {seat: place for place, seat in enumerate(standings, start=1)}

    result: dict[str, list[dict[str, Any]]] = {
        table_name: [] for table_name in TABLE_SCHEMAS
    }
    init_elements = [element for element in root if element.tag == "INIT"]
    if not init_elements:
        raise LogParseError("game has no <INIT> elements")
    result["games"].append(
        {
            "game_id": game_id,
            "lobby_type": lobby_type,
            "lobby_num": lobby_num,
            "total_hands": len(init_elements),
        }
    )
    for seat in range(4):
        final_score, uma = final_scores[seat]
        result["game_players"].append(
            {
                "game_id": game_id,
                "seat": seat,
                "player_name": names[seat],
                "dan": dans[seat],
                "rate": rates[seat],
                "sex": sexes[seat],
                "final_score": final_score,
                "uma": uma,
                "placement": placements[seat],
            }
        )

    hand_index = -1
    current: dict[str, Any] | None = None

    def finish_hand(hand: dict[str, Any]) -> None:
        hand_id = f"{game_id}_{hand['hand_index']}"
        terminals: list[ET.Element] = hand["terminals"]
        agaris = [element for element in terminals if element.tag == "AGARI"]
        draws = [element for element in terminals if element.tag == "RYUUKYOKU"]
        if agaris:
            outcome_type = "AGARI"
            draw_type = None
        elif draws:
            outcome_type = "RYUUKYOKU"
            draw_type = draws[-1].get("type") or "exhaustive"
        else:
            raise LogParseError(f"hand {hand['hand_index']} has no AGARI or RYUUKYOKU")

        score_vectors = [
            [int(value) for value in _csv_values(element.get("sc"), "sc", 8)]
            for element in terminals
        ]
        start_scores = [score_vectors[0][seat * 2] * 100 for seat in range(4)]
        score_deltas = [
            sum(vector[seat * 2 + 1] for vector in score_vectors) * 100
            for seat in range(4)
        ]

        winners: dict[int, dict[str, Any]] = {}
        dealt_in_seats: set[int] = set()
        final_closed_hands: dict[int, list[str]] = {}
        for agari in agaris:
            winner_seat = _required_int(agari, "who")
            from_seat = _required_int(agari, "fromWho")
            if winner_seat not in range(4) or from_seat not in range(4):
                raise LogParseError("AGARI who/fromWho seat must be in 0..3")
            ten = _csv_values(agari.get("ten"), "ten")
            if len(ten) < 2:
                raise LogParseError("AGARI ten must contain at least fu and points")
            try:
                fu = int(ten[0])
                hand_points = int(ten[1])
            except ValueError as exc:
                raise LogParseError(f"invalid AGARI ten values: {ten!r}") from exc
            yaku = _parse_yaku(agari.get("yaku"), agari.get("yakuman"))
            final_closed_hands[winner_seat] = _parse_tile_ids(
                agari.get("hai"), "AGARI hai"
            )
            winning_tile = _tile_name(_required_int(agari, "machi"))
            winners[winner_seat] = {
                "win_type": "TSUMO" if winner_seat == from_seat else "RON",
                "fu": fu,
                "hand_points": hand_points,
                "limit_tier": _limit_tier(fu, yaku),
                "winning_tile": winning_tile,
            }
            for raw_meld in _csv_values(agari.get("m"), "AGARI m") if agari.get("m") else []:
                add_meld(hand, raw_meld, winner_seat)
            if winner_seat != from_seat:
                dealt_in_seats.add(from_seat)
            for yaku_id, han in yaku:
                result["hand_yaku"].append(
                    {
                        "hand_id": hand_id,
                        "winner_seat": winner_seat,
                        "yaku_id": yaku_id,
                        "yaku_name": YAKU_NAMES[yaku_id],
                        "han": 13 if 36 <= yaku_id <= 51 else han,
                    }
                )

        tenpai_seats = set(winners)
        for draw in draws:
            for seat in range(4):
                raw_hand = draw.get(f"hai{seat}")
                if raw_hand is not None:
                    tenpai_seats.add(seat)
                    final_closed_hands[seat] = _parse_tile_ids(
                        raw_hand, f"RYUUKYOKU hai{seat}"
                    )

        result["hands"].append(
            {
                "hand_id": hand_id,
                "game_id": game_id,
                "hand_index": hand["hand_index"],
                "round_num": hand["round_num"],
                "honba": hand["honba"],
                "riichi_sticks": hand["riichi_sticks"],
                "dealer_seat": hand["dealer_seat"],
                "dora_indicator": hand["dora_indicator"],
                "outcome_type": outcome_type,
                "draw_type": draw_type,
                "is_double_ron": len(agaris) > 1,
            }
        )
        for seat in range(4):
            winner = winners.get(seat)
            result["hand_results"].append(
                {
                    "hand_id": hand_id,
                    "game_id": game_id,
                    "seat": seat,
                    "is_dealer": seat == hand["dealer_seat"],
                    "start_score": start_scores[seat],
                    "score_delta": score_deltas[seat],
                    "declared_riichi": seat in hand["riichi_seats"],
                    "is_tenpai": seat in tenpai_seats,
                    "is_winner": winner is not None,
                    "win_type": winner["win_type"] if winner else None,
                    "dealt_in": seat in dealt_in_seats,
                    "fu": winner["fu"] if winner else None,
                    "hand_points": winner["hand_points"] if winner else None,
                    "limit_tier": winner["limit_tier"] if winner else None,
                    "initial_hand": hand["initial_hands"][seat],
                    "final_closed_hand": final_closed_hands.get(seat),
                    "open_melds": hand["melds"][seat],
                    "winning_tile": winner["winning_tile"] if winner else None,
                }
            )

    def add_meld(hand: dict[str, Any], raw_meld: str, actor_seat: int) -> None:
        if raw_meld in hand["meld_codes"][actor_seat]:
            return
        description, _ = _decode_meld(raw_meld, actor_seat)
        hand["meld_codes"][actor_seat].add(raw_meld)
        hand["melds"][actor_seat].append(description)

    for element in root:
        if element.tag == "INIT":
            if current is not None:
                finish_hand(current)
            hand_index += 1
            seed = [int(value) for value in _csv_values(element.get("seed"), "INIT seed", 6)]
            current = {
                "hand_index": hand_index,
                "round_num": seed[0],
                "honba": seed[1],
                "riichi_sticks": seed[2],
                "dealer_seat": _required_int(element, "oya"),
                "dora_indicator": _tile_name(seed[5]),
                "riichi_seats": set(),
                "terminals": [],
                "initial_hands": {
                    seat: _parse_tile_ids(
                        element.get(f"hai{seat}"), f"INIT hai{seat}", expected=13
                    )
                    for seat in range(4)
                },
                "melds": [[] for _ in range(4)],
                "meld_codes": [set() for _ in range(4)],
            }
            if current["dealer_seat"] not in range(4):
                raise LogParseError("INIT oya seat must be in 0..3")
        elif current is not None and element.tag == "REACH" and element.get("step") == "2":
            seat = _required_int(element, "who")
            if seat not in range(4):
                raise LogParseError("REACH who seat must be in 0..3")
            current["riichi_seats"].add(seat)
        elif current is not None and element.tag == "N":
            seat = _required_int(element, "who")
            if seat not in range(4):
                raise LogParseError("N who seat must be in 0..3")
            for raw_meld in _csv_values(element.get("m"), "N m"):
                add_meld(current, raw_meld, seat)
        elif current is not None and element.tag in ("AGARI", "RYUUKYOKU"):
            current["terminals"].append(element)

    if current is not None:
        finish_hand(current)
    if len(result["hands"]) != len(init_elements):
        raise LogParseError("not every INIT was converted into a hand")
    return result


def export_database(
    database: Path,
    output_dir: Path,
    limit: int | None = None,
    batch_games: int = 500,
) -> dict[str, int]:
    """Stream four-player logs from SQLite to one Parquet file per table."""
    if batch_games < 1:
        raise ValueError("batch_games must be a positive integer")
    if limit is not None and limit < 1:
        raise ValueError("limit must be a positive integer")

    output_dir.mkdir(parents=True, exist_ok=True)
    temporary_paths: dict[str, Path] = {}
    row_counts = {table_name: 0 for table_name in TABLE_SCHEMAS}
    buffers: dict[str, list[dict[str, Any]]] = {
        table_name: [] for table_name in TABLE_SCHEMAS
    }

    try:
        with ExitStack() as stack:
            writers: dict[str, pq.ParquetWriter] = {}
            for table_name, schema in TABLE_SCHEMAS.items():
                with tempfile.NamedTemporaryFile(
                    prefix=f".{table_name}.", suffix=".tmp", dir=output_dir, delete=False
                ) as temporary_file:
                    temporary_paths[table_name] = Path(temporary_file.name)
                writers[table_name] = stack.enter_context(
                    pq.ParquetWriter(
                        str(temporary_paths[table_name]),
                        schema,
                        compression="zstd",
                    )
                )

            def flush() -> None:
                for table_name, rows in buffers.items():
                    if rows:
                        table = pa.Table.from_pylist(rows, schema=TABLE_SCHEMAS[table_name])
                        writers[table_name].write_table(table)
                        row_counts[table_name] += len(rows)
                        rows.clear()

            connection = sqlite3.connect(database)
            connection.text_factory = bytes
            try:
                query = (
                    "SELECT log_id, log_content FROM logs "
                    "WHERE is_hirosima = 0 AND log_content IS NOT NULL "
                    "ORDER BY log_id"
                )
                if limit is not None:
                    query += f" LIMIT {int(limit)}"
                cursor = connection.execute(query)
                processed_games = 0
                while batch := cursor.fetchmany(100):
                    for raw_game_id, compressed_xml in batch:
                        game_id = raw_game_id.decode("utf-8")
                        try:
                            xml_content = decompress_log_content(compressed_xml)
                            parsed = parse_game(game_id, xml_content)
                        except (OSError, EOFError, UnicodeError, LogParseError, ValueError) as exc:
                            raise LogParseError(f"failed to process game {game_id}: {exc}") from exc
                        for table_name, rows in parsed.items():
                            buffers[table_name].extend(rows)
                        processed_games += 1
                        if processed_games % batch_games == 0:
                            flush()
                            print(f"Processed {processed_games:,} games", flush=True)
                flush()
                print(f"Processed {processed_games:,} games total", flush=True)
            finally:
                connection.close()

        for table_name, temporary_path in temporary_paths.items():
            os.replace(temporary_path, output_dir / f"{table_name}.parquet")
            row_counts[table_name] += sum(len(rows) for rows in buffers[table_name])
        return row_counts
    finally:
        for temporary_path in temporary_paths.values():
            temporary_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert four-player games in merged.db into clean Parquet tables."
    )
    parser.add_argument(
        "database",
        nargs="?",
        type=Path,
        default=Path("data/02_intermediate/merged.db"),
        help="Input SQLite database (default: data/02_intermediate/merged.db)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("data/03_primary"),
        help="Output directory (default: data/03_primary)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Process only the first N matching games (useful for validation)",
    )
    parser.add_argument(
        "--batch-games",
        type=int,
        default=500,
        help="Games per in-memory write batch (default: 500)",
    )
    args = parser.parse_args()

    counts = export_database(args.database, args.output, args.limit, args.batch_games)
    for table_name, count in counts.items():
        print(f"{args.output / f'{table_name}.parquet'}: {count:,} rows")


if __name__ == "__main__":
    main()
