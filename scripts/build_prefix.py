"""Build the fixed ~50k-token prefix: a realistic system prompt plus a real public code chunk.

Code source: CPython standard library modules (Python Software Foundation License).
The output is committed to the repo together with its SHA-256 so anyone can verify they ran
the same bytes. Run once; re-running on a different Python version will change the hash.

Usage: python scripts/build_prefix.py [--target-chars 175000] [--tiny-chars 20000]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX_DIR = ROOT / "prefix"
# Fixed order so the build is reproducible on the same Python version.
FILES = ["argparse.py", "asyncio/tasks.py", "json/decoder.py", "json/encoder.py", "asyncio/base_events.py"]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target-chars", type=int, default=175_000)
    ap.add_argument("--tiny-chars", type=int, default=20_000)
    args = ap.parse_args()

    stdlib = Path(sysconfig.get_paths()["stdlib"])
    parts, manifest_files, total = [], [], 0
    for rel in FILES:
        if total >= args.target_chars:
            break
        text = (stdlib / rel).read_text(encoding="utf-8")
        header = f"\n\n===== FILE: cpython/Lib/{rel} =====\n"
        remaining = args.target_chars - total - len(header)
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[:remaining]
            text = text[: text.rfind("\n") + 1]  # cut on a line boundary
        parts.append(header + text)
        total += len(header) + len(text)
        manifest_files.append({"file": f"cpython/Lib/{rel}", "chars": len(text), "sha256": sha256_text(text)})
    code = "".join(parts)

    system_prompt = (PREFIX_DIR / "system_prompt.txt").read_text(encoding="utf-8")
    full = system_prompt + code
    tiny = system_prompt + code[: args.tiny_chars][: args.tiny_chars].rsplit("\n", 1)[0] + "\n"

    (PREFIX_DIR / "code_chunk.txt").write_text(code, encoding="utf-8")
    (PREFIX_DIR / "prefix_full.txt").write_text(full, encoding="utf-8")
    (PREFIX_DIR / "prefix_tiny.txt").write_text(tiny, encoding="utf-8")
    manifest = {
        "python_version": sysconfig.get_python_version(),
        "license": "Python Software Foundation License (https://docs.python.org/3/license.html)",
        "files": manifest_files,
        "system_prompt_sha256": sha256_text(system_prompt),
        "full": {"chars": len(full), "sha256": sha256_text(full), "approx_tokens_at_3p5_chars_per_token": round(len(full) / 3.5)},
        "tiny": {"chars": len(tiny), "sha256": sha256_text(tiny), "approx_tokens_at_3p5_chars_per_token": round(len(tiny) / 3.5)},
        "note": "approx tokens are a rough estimate only. Real counts come from each provider's usage fields on call 1.",
    }
    (PREFIX_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (PREFIX_DIR / "PREFIX_SHA256.txt").write_text(
        f"full  {manifest['full']['sha256']}\ntiny  {manifest['tiny']['sha256']}\n", encoding="utf-8"
    )
    print(json.dumps({"full": manifest["full"], "tiny": manifest["tiny"]}, indent=2))


if __name__ == "__main__":
    main()
