"""Serve the hand explorer and page through the reporting Parquet files.

Run from the repository root with:
    python -m dashboard.server
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import threading
from bisect import bisect_right
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.parquet as pq


DETAIL_COLUMNS = [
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
    "yaku_combination",
    "initial_hand",
    "final_closed_hand",
    "final_hand_tiles",
    "final_melds",
    "called_tiles",
    "retained_tiles",
    "removed_tiles",
    "added_tiles",
    "retained_tile_count",
    "removed_tile_count",
    "added_tile_count",
    "multiset_jaccard_similarity",
    "has_open_calls",
    "meld_count",
]


class HandStore:
    """Random-access view of the dashboard report, cached one row group at a time."""

    def __init__(self, data_dir: Path) -> None:
        details_path = data_dir / "winning_hand_details.parquet"
        hand_summary_path = data_dir / "hand_change_summary.parquet"
        yaku_summary_path = data_dir / "yaku_combination_summary.parquet"
        for path in (details_path, hand_summary_path, yaku_summary_path):
            if not path.is_file():
                raise FileNotFoundError(
                    f"Missing report file {path}; run the hand-analysis pipeline first."
                )

        self._parquet = pq.ParquetFile(details_path)
        missing_columns = set(DETAIL_COLUMNS) - set(self._parquet.schema_arrow.names)
        if missing_columns:
            raise ValueError(
                f"{details_path} is missing required columns: "
                f"{', '.join(sorted(missing_columns))}"
            )

        self.total = self._parquet.metadata.num_rows
        self._row_group_ends: list[int] = []
        total_rows = 0
        for row_group_index in range(self._parquet.metadata.num_row_groups):
            total_rows += self._parquet.metadata.row_group(row_group_index).num_rows
            self._row_group_ends.append(total_rows)

        self._cache_lock = threading.Lock()
        self._cached_row_group = -1
        self._cached_table: pa.Table | None = None

        hand_summaries = pq.read_table(hand_summary_path).to_pylist()
        core_yaku = pq.read_table(
            yaku_summary_path,
            filters=[("combination_scope", "=", "core_yaku")],
        ).to_pylist()
        self.stats = {
            "total_winners": self.total,
            "hand_structures": hand_summaries,
            "top_core_yaku": sorted(
                core_yaku,
                key=lambda row: (-row["winner_count"], row["yaku_ids"]),
            )[:6],
        }

    def get_hand(self, index: int) -> dict[str, Any]:
        if index < 0 or index >= self.total:
            raise IndexError(f"winner index {index} is outside 0..{self.total - 1}")

        row_group_index = bisect_right(self._row_group_ends, index)
        group_start = (
            self._row_group_ends[row_group_index - 1] if row_group_index else 0
        )
        local_index = index - group_start

        with self._cache_lock:
            if row_group_index != self._cached_row_group:
                self._cached_table = self._parquet.read_row_group(
                    row_group_index,
                    columns=DETAIL_COLUMNS,
                )
                self._cached_row_group = row_group_index
            assert self._cached_table is not None
            row = self._cached_table.slice(local_index, 1).to_pylist()[0]
        row["row_index"] = index
        return row


def _handler_for(store: HandStore) -> type[BaseHTTPRequestHandler]:
    dashboard_dir = Path(__file__).resolve().parent
    asset_paths = {
        "/": dashboard_dir / "index.html",
        "/app.js": dashboard_dir / "app.js",
        "/styles.css": dashboard_dir / "styles.css",
        "/tiles/README.md": dashboard_dir / "tiles" / "README.md",
    }
    asset_paths.update(
        {
            f"/tiles/{path.name}": path
            for path in (dashboard_dir / "tiles").glob("*.svg")
        }
    )

    class DashboardHandler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(status, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:
            route = urlsplit(self.path).path
            if route == "/api/stats":
                self._send_json(200, store.stats)
                return
            if route.startswith("/api/hands/"):
                raw_index = route.removeprefix("/api/hands/")
                try:
                    index = int(raw_index)
                except ValueError:
                    self._send_json(400, {"error": "Hand index must be an integer."})
                    return
                try:
                    self._send_json(200, store.get_hand(index))
                except IndexError as exc:
                    self._send_json(404, {"error": str(exc)})
                return

            asset_path = asset_paths.get(route)
            if asset_path is None:
                self._send_json(404, {"error": "Not found."})
                return
            body = asset_path.read_bytes()
            content_type, _ = mimetypes.guess_type(asset_path.name)
            self._send(
                200,
                body,
                f"{content_type or 'application/octet-stream'}; charset=utf-8",
            )

        def log_message(self, format_string: str, *args: Any) -> None:
            print(f"{self.address_string()} - {format_string % args}")

    return DashboardHandler


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the local winning-hand dashboard."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data/04_reporting"),
        help="Directory containing the hand-analysis report Parquet files.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    store = HandStore(args.data_dir)
    server = ThreadingHTTPServer((args.host, args.port), _handler_for(store))
    print(f"Hand explorer ready at http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down hand explorer.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
