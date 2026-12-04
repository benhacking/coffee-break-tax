import asyncio
import random
import sqlite3

from coffee_break_tax.clock import VirtualClock
from coffee_break_tax.config import Config
from coffee_break_tax.providers.mock import build_mock_provider
from coffee_break_tax.run import amain, parse_args


def run_cli(argv):
    return asyncio.run(amain(parse_args(argv)))


def rows(db_path, sql, params=()):
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    try:
        return list(c.execute(sql, params))
    finally:
        c.close()


def mock_provider(model_key, **kw):
    cfg = Config.load()
    clock = VirtualClock()
    p = build_mock_provider(model_key, cfg.models[model_key], cfg.experiment["hit_min_fraction"], clock, **kw)
    return cfg, clock, p
