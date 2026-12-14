"""Fail-closed configuration gate for scheduled PAPER-only execution."""
from __future__ import annotations

import os
from psycopg.conninfo import conninfo_to_dict


def require_isolated_paper_configuration(environ=None):
    """Require explicit PAPER opt-in and separate named MKD/PAPER databases.

    The runtime cycle also verifies ``current_database()`` after connecting.
    This configuration gate prevents accidental execution through a missing,
    shared, or misnamed DSN before opening either database connection.
    """
    env = os.environ if environ is None else environ
    if env.get("QE_ENABLE_PAPER") != "1":
        raise ValueError("PAPER execution disabled")
    if env.get("QE_PAPER_ISOLATED") != "1":
        raise ValueError("explicit isolated PAPER database required")
    mkd_dsn, paper_dsn = env.get("MKD_DSN"), env.get("QE_PAPER_DSN")
    if not mkd_dsn or not paper_dsn:
        raise ValueError("separate MKD_DSN and QE_PAPER_DSN are required")
    try:
        mkd = conninfo_to_dict(mkd_dsn)
        paper = conninfo_to_dict(paper_dsn)
    except Exception as exc:
        raise ValueError("invalid database connection configuration") from exc
    if (mkd.get("dbname") != "market_data_hub"
            or paper.get("dbname") != "quantedge_paper"
            or mkd == paper):
        raise ValueError("isolated MarketDataHub and QuantEdge PAPER databases required")
    return {"mkd_dsn": mkd_dsn, "paper_dsn": paper_dsn}


def require_observed_paper_configuration(environ=None):
    """Require the separately gated, no-broker pending-open PAPER path."""
    env = os.environ if environ is None else environ
    config = require_isolated_paper_configuration(env)
    if env.get("QE_PAPER_OBSERVED_MODE") != "1":
        raise ValueError("pending-open PAPER mode is not explicitly enabled")
    if env.get("BROKER_ENABLED", "").lower() in ("1", "true", "yes") or \
            env.get("LIVE_EXECUTION_AUTHORIZED", "").lower() in ("1", "true", "yes"):
        raise ValueError("observed PAPER cycle cannot run with live execution enabled")
    if env.get("QE_PAPER_FX_PROVIDER", "ecb") != "ecb":
        raise ValueError("observed PAPER requires qualified ECB FX")
    from decimal import Decimal
    import re
    mode = env.get("QE_PAPER_FRACTIONAL", "0")
    fee = env.get("QE_PAPER_FEE_EUR", "0")
    if mode not in ("0", "1") or not re.fullmatch(r"[0-9]{1,10}(?:[.][0-9]{1,8})?", fee):
        raise ValueError("invalid observed PAPER sizing or fee")
    config.update(fractional=mode == "1", fee=Decimal(fee))
    config["fx_provider"] = "ecb"
    config["allow_staged_simulation"] = (
        env.get("QE_PAPER_ALLOW_STAGED_SIMULATION") == "1")
    benchmark_policy_file = env.get("QE_PAPER_BENCHMARKS_FILE")
    if not benchmark_policy_file:
        raise ValueError("explicit per-market EUR/USD PAPER benchmark policy is required")
    config["benchmark_policy_file"] = benchmark_policy_file
    return config
