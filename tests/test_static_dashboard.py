import gzip
import json
import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from pipelines.hand_analysis import REPORT_SCHEMAS
from pipelines.static_dashboard import STATIC_DETAIL_COLUMNS, export_static_dashboard


class StaticDashboardTests(unittest.TestCase):
    def test_exports_stats_assets_and_chunked_hand_data(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            report_dir = root / "reports"
            output_dir = root / "site"
            report_dir.mkdir()

            details = [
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
                for index in range(3)
            ]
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

            result = export_static_dashboard(report_dir, output_dir, chunk_size=2)

            self.assertEqual(result, {"winners": 3, "chunks": 2})
            manifest = json.loads(
                (output_dir / "data" / "manifest.json").read_text()
            )
            self.assertEqual(manifest["total_winners"], 3)
            self.assertEqual(manifest["fields"], STATIC_DETAIL_COLUMNS)

            first_chunk = json.loads(
                gzip.decompress(
                    (output_dir / "data" / "hands-00000.json.gz").read_bytes()
                )
            )
            second_chunk = json.loads(
                gzip.decompress(
                    (output_dir / "data" / "hands-00001.json.gz").read_bytes()
                )
            )
            self.assertEqual(first_chunk["first_index"], 0)
            self.assertEqual(len(first_chunk["hands"]), 2)
            self.assertEqual(second_chunk["first_index"], 2)
            self.assertEqual(len(second_chunk["hands"]), 1)
            self.assertEqual(
                first_chunk["hands"][1][manifest["fields"].index("hand_id")],
                "game-1_0",
            )

            stats = json.loads((output_dir / "data" / "stats.json").read_text())
            self.assertEqual(stats["total_winners"], 3)
            self.assertEqual(stats["top_core_yaku"][0]["yaku_ids"], [8])
            index_html = (output_dir / "index.html").read_text()
            self.assertIn('name="dashboard-data-mode" content="static"', index_html)
            self.assertTrue((output_dir / "tiles" / "MJt1-.svg").is_file())
            self.assertTrue((output_dir / "tiles" / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
