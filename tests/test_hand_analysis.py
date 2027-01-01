import tempfile
import unittest
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from pipelines.hand_analysis import _compare_hands, export_hand_analysis


class HandComparisonTests(unittest.TestCase):
    def test_compares_closed_hands_as_tile_multisets(self) -> None:
        comparison = _compare_hands(
            ["1m", "2m", "3m"],
            ["2m", "3m", "4m", "5m"],
            [],
        )

        self.assertEqual(comparison["retained_tiles"], ["2m", "3m"])
        self.assertEqual(comparison["removed_tiles"], ["1m"])
        self.assertEqual(comparison["added_tiles"], ["4m", "5m"])
        self.assertEqual(comparison["multiset_jaccard_similarity"], 0.4)

    def test_kakan_replaces_its_pon_in_final_hand(self) -> None:
        comparison = _compare_hands(
            [
                "1m", "2m", "3m", "5p", "5p", "7s", "8s",
                "9s", "1z", "1z", "2z", "3z", "4z",
            ],
            ["7s", "8s", "9s", "1z", "1z", "2z", "3z", "4z", "5p0"],
            [
                "pon:5p,5p,5p;called=5p;from=1",
                "kakan:5p,5p,5p,5p0;called=5p;from=1",
                "chi:1m,2m,3m;called=3m;from=2",
            ],
        )

        self.assertEqual([meld["kind"] for meld in comparison["final_melds"]], ["kakan", "chi"])
        self.assertEqual(len(comparison["final_hand_tiles"]), 16)
        self.assertEqual(comparison["called_tiles"], ["3m", "5p"])
        self.assertEqual(comparison["removed_tiles"], [])


class HandAnalysisExportTests(unittest.TestCase):
    def test_exports_dashboard_details_and_summaries(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            input_dir = root / "input"
            output_dir = root / "report"
            input_dir.mkdir()

            results = pa.Table.from_pylist(
                [
                    {
                        "game_id": "game",
                        "hand_id": "game_0",
                        "seat": 0,
                        "is_winner": True,
                        "win_type": "TSUMO",
                        "winning_tile": "3m",
                        "initial_hand": ["1m", "2m"],
                        "final_closed_hand": ["1m", "2m", "3m"],
                        "open_melds": [],
                    }
                ]
            )
            hands = pa.Table.from_pylist(
                [
                    {
                        "hand_id": "game_0",
                        "round_num": 3,
                        "dealer_seat": 3,
                    }
                ]
            )
            yaku = pa.Table.from_pylist(
                [
                    {
                        "hand_id": "game_0",
                        "winner_seat": 0,
                        "yaku_id": 8,
                        "yaku_name": "tanyao",
                        "han": 1,
                    },
                    {
                        "hand_id": "game_0",
                        "winner_seat": 0,
                        "yaku_id": 52,
                        "yaku_name": "dora",
                        "han": 1,
                    },
                ]
            )
            pq.write_table(results, input_dir / "hand_results.parquet")
            pq.write_table(hands, input_dir / "hands.parquet")
            pq.write_table(yaku, input_dir / "hand_yaku.parquet")

            row_counts = export_hand_analysis(input_dir, output_dir, batch_size=1)

            self.assertEqual(row_counts["winning_hand_details"], 1)
            details = pq.read_table(output_dir / "winning_hand_details.parquet")
            detail = details.to_pylist()[0]
            self.assertEqual(detail["yaku_ids"], [8, 52])
            self.assertEqual(detail["round_num"], 3)
            self.assertEqual(detail["dealer_seat"], 3)
            self.assertEqual(detail["retained_tiles"], ["1m", "2m"])
            self.assertEqual(detail["added_tiles"], ["3m"])

            combinations = pq.read_table(
                output_dir / "yaku_combination_summary.parquet"
            ).to_pylist()
            self.assertEqual(
                {(row["combination_scope"], tuple(row["yaku_ids"])) for row in combinations},
                {("all_yaku", (8, 52)), ("core_yaku", (8,))},
            )
            self.assertEqual(
                pq.read_table(output_dir / "hand_change_summary.parquet").num_rows,
                2,
            )


if __name__ == "__main__":
    unittest.main()
