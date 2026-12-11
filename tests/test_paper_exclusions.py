import unittest

from quantedge.cycle_cli import observed_paper_universe


class ObservedPaperExclusionTests(unittest.TestCase):
    def setUp(self):
        excluded_members = [
            ("CSG.AS", "XAMS", "EUR"),
            ("FDXF", "XNYS", "USD"),
            ("HONA", "XNAS", "USD"),
            ("TPEIR.AT", "XATH", "EUR"),
        ]
        regular_members = [(f"OK{i}", "XPAR", "EUR") for i in range(8)]
        self.members = excluded_members + regular_members
        self.manifest = {"markets": {"SP500": [
            {"symbol": symbol, "mic": mic, "currency": currency}
            for symbol, mic, currency in self.members[:3]],
            "EURONEXT": [
                {"symbol": symbol, "mic": mic, "currency": currency}
                for symbol, mic, currency in self.members[3:]]}}
        self.current = {}
        self.expected = set()
        for index, (symbol, mic, currency) in enumerate(self.members):
            instrument = f"00000000-0000-0000-0000-{index + 1:012d}"
            self.expected.add(instrument)
            self.current[(symbol, mic, currency)] = {
                "instrument_id": instrument, "symbol": symbol, "mic": mic,
                "currency": currency, "provider": "yahoo",
                "instrument_status": "active",
            }

    def test_only_four_named_instruments_leave_the_paper_universe(self):
        by_mic, expected, excluded = observed_paper_universe(
            self.manifest, self.current, self.expected)
        self.assertEqual(len(expected), 8)
        self.assertEqual(sum(map(len, by_mic.values())), 8)
        self.assertEqual({row["symbol"] for row in excluded},
                         {"CSG.AS", "FDXF", "HONA", "TPEIR.AT"})
        self.assertTrue(all(row["reason_code"] ==
                            "TEMPORARILY_EXCLUDED_INCOMPLETE_MKD_HISTORY"
                            for row in excluded))
        self.assertEqual(expected | {row["instrument_id"] for row in excluded},
                         self.expected)

    def test_unknown_or_missing_membership_still_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "partition"):
            observed_paper_universe(self.manifest, self.current,
                                    self.expected | {"99999999-0000-0000-0000-000000000001"})
        del self.current[("OK0", "XPAR", "EUR")]
        with self.assertRaisesRegex(ValueError, "identity is missing"):
            observed_paper_universe(self.manifest, self.current, self.expected)

    def test_an_unlisted_symbol_is_not_implicitly_excluded(self):
        member = {"symbol": "CSG.AS", "mic": "XETR", "currency": "EUR"}
        identity = {("CSG.AS", "XETR", "EUR"): {
            "instrument_id": "00000000-0000-0000-0000-000000000999",
            "symbol": "CSG.AS", "mic": "XETR", "currency": "EUR",
            "provider": "yahoo", "instrument_status": "active"}}
        by_mic, expected, excluded = observed_paper_universe(
            {"markets": {"SP500": [member], "EURONEXT": []}},
            identity, {"00000000-0000-0000-0000-000000000999"})
        self.assertEqual(excluded, [])
        self.assertEqual(expected, {"00000000-0000-0000-0000-000000000999"})
        self.assertEqual(len(by_mic["XETR"]), 1)


if __name__ == "__main__":
    unittest.main()
