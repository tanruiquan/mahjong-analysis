import unittest

from pipelines.xml_to_parquet import parse_game


class ParseGameTests(unittest.TestCase):
    def test_parses_win_and_player_results(self) -> None:
        xml = b"""\
        <mjloggm ver="2.3">
          <GO type="161" lobby="0" />
          <UN n0="East" n1="%E5%8D%97" n2="West" n3="North"
              dan="10,11,12,13" rate="1800.5,1900,2000,2100"
              sx="M,F,M,F" />
          <INIT seed="0,1,2,3,4,57" ten="250,250,250,250" oya="0"
                hai0="0,1,2,3,4,16,20,35,44,52,88,108,132"
                hai1="4,8,12,16,20,24,28,32,36,40,44,48,52"
                hai2="5,9,13,17,21,25,29,33,37,41,45,49,53"
                hai3="6,10,14,18,22,26,30,34,38,42,46,50,54" />
          <REACH who="1" step="2" />
          <N who="1" m="42063" />
          <AGARI who="1" fromWho="2" ten="30,2000,0"
                 hai="52,0,36" machi="52" m="42063"
                 yaku="1,1,8,1,52,1"
                 sc="250,0,260,-10,240,10,250,0"
                 owari="250,10.0,300,30.0,200,-10.0,250,-30.0" />
        </mjloggm>
        """

        parsed = parse_game("sample-game", xml)

        self.assertEqual(parsed["games"][0]["total_hands"], 1)
        self.assertEqual(parsed["game_players"][1]["player_name"], "南")
        self.assertEqual(parsed["game_players"][1]["placement"], 1)
        self.assertEqual(parsed["hands"][0]["dora_indicator"], "6p")
        self.assertEqual(parsed["hands"][0]["outcome_type"], "AGARI")
        seat_results = parsed["hand_results"]
        self.assertEqual(seat_results[1]["start_score"], 26000)
        self.assertEqual(seat_results[1]["score_delta"], -1000)
        self.assertTrue(seat_results[1]["declared_riichi"])
        self.assertTrue(seat_results[1]["is_winner"])
        self.assertEqual(seat_results[1]["win_type"], "RON")
        self.assertTrue(seat_results[2]["dealt_in"])
        self.assertEqual(
            seat_results[0]["initial_hand"],
            [
                "1m", "1m", "1m", "1m", "2m", "5m0", "6m", "9m",
                "3p", "5p0", "5s0", "1z", "7z",
            ],
        )
        self.assertEqual(seat_results[1]["final_closed_hand"], ["1m", "1p", "5p0"])
        self.assertEqual(seat_results[1]["winning_tile"], "5p0")
        self.assertEqual(
            seat_results[1]["open_melds"],
            ["chi:7p,8p,9p;called=9p;from=0"],
        )
        self.assertEqual(seat_results[0]["open_melds"], [])
        self.assertEqual(
            [row["yaku_name"] for row in parsed["hand_yaku"]],
            ["riichi", "tanyao", "dora"],
        )

    def test_parses_exhaustive_draw_and_tenpai(self) -> None:
        xml = b"""\
        <mjloggm ver="2.3">
          <GO type="161" lobby="0" />
          <UN n0="A" n1="B" n2="C" n3="D"
              dan="1,1,1,1" rate="1500,1500,1500,1500" sx="M,M,M,M" />
          <INIT seed="4,0,0,1,2,0" ten="250,250,250,250" oya="3"
                hai0="0,1,2,3,4,5,6,7,8,9,10,11,12"
                hai1="13,14,15,16,17,18,19,20,21,22,23,24,25"
                hai2="26,27,28,29,30,31,32,33,34,35,36,37,38"
                hai3="39,40,41,42,43,44,45,46,47,48,49,50,51" />
          <RYUUKYOKU sc="250,-10,250,-10,250,30,250,-10"
                     hai0="1,2,3" hai2="4,5,6"
                     owari="240,-10.0,240,-10.0,280,30.0,240,-10.0" />
        </mjloggm>
        """

        parsed = parse_game("draw-game", xml)

        self.assertEqual(parsed["hands"][0]["outcome_type"], "RYUUKYOKU")
        self.assertEqual(parsed["hands"][0]["draw_type"], "exhaustive")
        self.assertTrue(parsed["hand_results"][0]["is_tenpai"])
        self.assertFalse(parsed["hand_results"][1]["is_tenpai"])
        self.assertTrue(parsed["hand_results"][2]["is_tenpai"])

    def test_combines_score_changes_for_multiple_winners(self) -> None:
        xml = b"""\
        <mjloggm ver="2.3">
          <GO type="161" lobby="0" />
          <UN n0="A" n1="B" n2="C" n3="D"
              dan="1,1,1,1" rate="1500,1500,1500,1500" sx="M,M,M,M" />
          <INIT seed="0,0,0,1,2,0" ten="250,250,250,250" oya="0"
                hai0="0,1,2,3,4,5,6,7,8,9,10,11,12"
                hai1="13,14,15,16,17,18,19,20,21,22,23,24,25"
                hai2="26,27,28,29,30,31,32,33,34,35,36,37,38"
                hai3="39,40,41,42,43,44,45,46,47,48,49,50,51" />
          <AGARI who="1" fromWho="0" ten="30,2000,0" hai="13,14,15" machi="15"
                 yaku="1,1" sc="250,-20,250,20,250,0,250,0" />
          <AGARI who="2" fromWho="0" ten="30,2000,0" hai="26,27,28" machi="28"
                 yaku="8,1" sc="230,-30,270,0,250,30,250,0"
                 owari="200,-20.0,270,20.0,280,10.0,250,-10.0" />
        </mjloggm>
        """

        parsed = parse_game("double-ron", xml)

        self.assertTrue(parsed["hands"][0]["is_double_ron"])
        self.assertEqual(parsed["hand_results"][0]["start_score"], 25000)
        self.assertEqual(parsed["hand_results"][0]["score_delta"], -5000)
        self.assertTrue(parsed["hand_results"][1]["is_winner"])
        self.assertTrue(parsed["hand_results"][2]["is_winner"])

    def test_parses_yakuman_attribute(self) -> None:
        xml = b"""\
        <mjloggm ver="2.3">
          <GO type="161" lobby="0" />
          <UN n0="A" n1="B" n2="C" n3="D"
              dan="1,1,1,1" rate="1500,1500,1500,1500" sx="M,M,M,M" />
          <INIT seed="0,0,0,1,2,0" ten="250,250,250,250" oya="0"
                hai0="0,1,2,3,4,5,6,7,8,9,10,11,12"
                hai1="13,14,15,16,17,18,19,20,21,22,23,24,25"
                hai2="26,27,28,29,30,31,32,33,34,35,36,37,38"
                hai3="39,40,41,42,43,44,45,46,47,48,49,50,51" />
          <AGARI who="1" fromWho="1" ten="40,32000,5" hai="52,56,60"
                 machi="60" yakuman="39"
                 sc="250,0,250,320,250,-320,250,0"
                 owari="250,-15.0,570,70.0,-70,-65.0,250,10.0" />
        </mjloggm>
        """

        parsed = parse_game("yakuman-game", xml)

        self.assertEqual(
            parsed["hand_yaku"],
            [
                {
                    "hand_id": "yakuman-game_0",
                    "winner_seat": 1,
                    "yaku_id": 39,
                    "yaku_name": "daisangen",
                    "han": 13,
                }
            ],
        )
        self.assertEqual(parsed["hand_results"][1]["limit_tier"], "Yakuman")


if __name__ == "__main__":
    unittest.main()
