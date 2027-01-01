import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pyarrow as pa
import pyarrow.parquet as pq

from dashboard.server import HandStore, _handler_for
from pipelines.hand_analysis import REPORT_SCHEMAS


class DashboardAssetTests(unittest.TestCase):
    def test_serves_tile_art_and_rejects_unknown_assets(self) -> None:
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            _handler_for(object.__new__(HandStore)),
        )
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(f"{base_url}/tiles/MJt1-.svg") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "image/svg+xml")
                self.assertIn(b"<svg", response.read())

            with urlopen(f"{base_url}/tiles/README.md") as response:
                self.assertEqual(response.status, 200)
                self.assertIn(
                    b"Creative Commons Attribution-ShareAlike 4.0",
                    response.read(),
                )

            with self.assertRaises(HTTPError) as error:
                urlopen(f"{base_url}/tiles/unknown.svg")
            self.assertEqual(error.exception.code, 404)
            error.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class HandStoreTests(unittest.TestCase):
    def test_loads_random_access_rows_across_parquet_row_groups(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            report_dir = Path(temporary_directory)
            details = []
            for index in range(3):
                details.append(
                    {
                        "game_id": f"game-{index}",
                        "hand_id": f"game-{index}_0",
                        "round_num": 0,
                        "dealer_seat": 0,
                        "seat": index,
                        "win_type": "TSUMO",
                        "winning_tile": "1m",
                        "yaku_ids": [8],
                        "yaku_names": ["tanyao"],
                        "yaku_han": [1],
                        "yaku_combination": "tanyao [8]",
                        "initial_hand": ["1m"],
                        "final_closed_hand": ["1m"],
                        "final_hand_tiles": ["1m"],
                        "final_melds": [],
                        "called_tiles": [],
                        "retained_tiles": ["1m"],
                        "removed_tiles": [],
                        "added_tiles": [],
                        "initial_tile_count": 1,
                        "final_tile_count": 1,
                        "retained_tile_count": 1,
                        "removed_tile_count": 0,
                        "added_tile_count": 0,
                        "multiset_jaccard_similarity": 1.0,
                        "has_open_calls": False,
                        "meld_count": 0,
                    }
                )
            pq.write_table(
                pa.Table.from_pylist(
                    details,
                    schema=REPORT_SCHEMAS["winning_hand_details"],
                ),
                report_dir / "winning_hand_details.parquet",
                row_group_size=2,
            )
            pq.write_table(
                pa.Table.from_pylist(
                    [
                        {
                            "hand_structure": "all",
                            "winner_count": 3,
                            "winner_share": 1.0,
                            "mean_initial_tile_count": 1.0,
                            "mean_final_tile_count": 1.0,
                            "mean_retained_tile_count": 1.0,
                            "mean_removed_tile_count": 0.0,
                            "mean_added_tile_count": 0.0,
                            "mean_multiset_jaccard_similarity": 1.0,
                        }
                    ],
                    schema=REPORT_SCHEMAS["hand_change_summary"],
                ),
                report_dir / "hand_change_summary.parquet",
            )
            pq.write_table(
                pa.Table.from_pylist(
                    [
                        {
                            "combination_scope": "core_yaku",
                            "yaku_ids": [8],
                            "yaku_names": ["tanyao"],
                            "combination_label": "tanyao [8]",
                            "winner_count": 3,
                            "winner_share": 1.0,
                        }
                    ],
                    schema=REPORT_SCHEMAS["yaku_combination_summary"],
                ),
                report_dir / "yaku_combination_summary.parquet",
            )

            store = HandStore(report_dir)

            self.assertEqual(store.total, 3)
            self.assertEqual(store.get_hand(2)["hand_id"], "game-2_0")
            self.assertEqual(store.get_hand(2)["row_index"], 2)
            self.assertEqual(store.stats["top_core_yaku"][0]["yaku_ids"], [8])
            with self.assertRaises(IndexError):
                store.get_hand(3)


if __name__ == "__main__":
    unittest.main()
