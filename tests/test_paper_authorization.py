import unittest

from quantedge.paper_authorization import require_isolated_paper_configuration


class PaperAuthorizationTests(unittest.TestCase):
    def test_execution_is_disabled_without_both_explicit_opt_ins(self):
        base = {"MKD_DSN": "dbname=market_data_hub host=localhost",
                "QE_PAPER_DSN": "dbname=quantedge_paper host=localhost"}
        with self.assertRaisesRegex(ValueError, "PAPER execution disabled"):
            require_isolated_paper_configuration(base)
        with self.assertRaisesRegex(ValueError, "explicit isolated"):
            require_isolated_paper_configuration(dict(base, QE_ENABLE_PAPER="1"))

    def test_requires_distinct_market_data_and_paper_database_dsns(self):
        base = {"QE_ENABLE_PAPER": "1", "QE_PAPER_ISOLATED": "1",
                "MKD_DSN": "dbname=market_data_hub host=/tmp/mkd port=5432",
                "QE_PAPER_DSN": "dbname=quantedge_paper host=/tmp/paper port=55432"}
        self.assertEqual(require_isolated_paper_configuration(base), {
            "mkd_dsn": base["MKD_DSN"], "paper_dsn": base["QE_PAPER_DSN"]})
        with self.assertRaisesRegex(ValueError, "isolated MarketDataHub"):
            require_isolated_paper_configuration(dict(base, QE_PAPER_DSN=base["MKD_DSN"]))
        with self.assertRaisesRegex(ValueError, "separate MKD_DSN"):
            require_isolated_paper_configuration({"QE_ENABLE_PAPER": "1",
                "QE_PAPER_ISOLATED": "1", "QE_PAPER_DSN": base["QE_PAPER_DSN"]})


if __name__ == "__main__":
    unittest.main()
