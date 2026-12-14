import unittest

from quantedge.paper_authorization import (require_isolated_paper_configuration,
                                           require_observed_paper_configuration)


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

    def test_observed_route_defaults_to_qualified_ecb_fx_and_staged_off(self):
        env = {"QE_ENABLE_PAPER": "1", "QE_PAPER_ISOLATED": "1",
               "QE_PAPER_OBSERVED_MODE": "1",
               "QE_PAPER_BENCHMARKS_FILE": "/etc/quantedge/benchmarks.json",
               "MKD_DSN": "dbname=market_data_hub host=/tmp/mkd port=5432",
               "QE_PAPER_DSN": "dbname=quantedge_paper host=/tmp/paper port=55432"}
        config = require_observed_paper_configuration(env)
        self.assertEqual(config["fx_provider"], "ecb")
        self.assertFalse(config["allow_staged_simulation"])
        self.assertFalse(config["fractional"])
        self.assertEqual(config["fee"], 0)
        costs = require_observed_paper_configuration(
            dict(env, QE_PAPER_FRACTIONAL="1", QE_PAPER_FEE_EUR="0.50"))
        self.assertTrue(costs["fractional"])
        self.assertEqual(costs["fee"], 0.5)
        for override in ({"QE_PAPER_FRACTIONAL": "yes"}, *(
                {"QE_PAPER_FEE_EUR": val} for val in ("NaN", "-1", "1e2", "0.000000001"))):
            with self.assertRaises(ValueError):
                require_observed_paper_configuration(dict(env, **override))
        with self.assertRaisesRegex(ValueError, "qualified ECB FX"):
            require_observed_paper_configuration(dict(env, QE_PAPER_FX_PROVIDER="yahoo"))
        with self.assertRaisesRegex(ValueError, "live execution enabled"):
            require_observed_paper_configuration(dict(env, BROKER_ENABLED="1"))
        missing_benchmarks = dict(env)
        missing_benchmarks.pop("QE_PAPER_BENCHMARKS_FILE")
        with self.assertRaisesRegex(ValueError, "explicit per-market"):
            require_observed_paper_configuration(missing_benchmarks)


if __name__ == "__main__":
    unittest.main()
