"""Load the YAML config files. Prices live only in config/prices.yaml."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"


def _load(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


@dataclass
class Config:
    models: dict
    prices: dict
    experiment: dict
    root: Path = ROOT

    @classmethod
    def load(cls, config_dir: Path | None = None) -> "Config":
        d = Path(config_dir) if config_dir else CONFIG_DIR
        cfg = cls(
            models=_load(d / "models.yaml")["models"],
            prices=_load(d / "prices.yaml"),
            experiment=_load(d / "experiment.yaml"),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        needed = {"input", "cache_write_short", "cache_write_long", "cache_read", "output", "source_urls"}
        for key in self.models:
            p = self.prices["models"].get(key)
            if p is None:
                raise ValueError(f"prices.yaml has no entry for model '{key}'")
            missing = needed - set(p)
            if missing:
                raise ValueError(f"prices.yaml model '{key}' is missing {sorted(missing)}")
        if not self.prices.get("as_of"):
            raise ValueError("prices.yaml needs an as_of date")

    def read_text(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def prefix_hashes(self) -> dict:
        out = {}
        for line in self.read_text(self.experiment["prefix"]["hashes"]).splitlines():
            name, _, digest = line.partition(" ")
            if name:
                out[name] = digest.strip()
        return out
