# The test prompt

Every trial sent the same prompt, `prefix_full.txt` (177,730 characters), with a short random salt line in front of it so that no two trials could share a cache entry.

## How it was built

`scripts/build_prefix.py` joins two parts:

1. **Instructions** (`system_prompt.txt`, 2,750 characters). A system prompt for an imaginary coding assistant called "Atlas", written for this experiment.
2. **Code** (`code_chunk.txt`, 174,980 characters). Source files from the CPython 3.13 standard library, in this fixed order, each under a `===== FILE: cpython/Lib/... =====` header:

| File | Characters used |
|---|---|
| `Lib/argparse.py` | 102,058 (whole file) |
| `Lib/asyncio/tasks.py` | 39,757 (whole file) |
| `Lib/json/decoder.py` | 12,872 (whole file) |
| `Lib/json/encoder.py` | 16,148 (whole file) |
| `Lib/asyncio/base_events.py` | 3,901 (the start of the file, cut at a line end to reach the target size) |

`MANIFEST.json` has the SHA-256 of each part, and `PREFIX_SHA256.txt` the hash of the finished prompts. The tests check the files against those hashes.

`prefix_tiny.txt` (22,705 characters) is the instructions plus the first part of the code. The harness uses it for its low-cost smoke test. The article's results all use the full prompt, except where the README says otherwise.

Rebuilding with `python scripts/build_prefix.py` reads the standard library of whichever Python runs it, so it only reproduces these exact bytes on Python 3.13 with the same library files.

## Where the code comes from, and its licence

- Repository: https://github.com/python/cpython (branch `3.13`, folder `Lib/`)
- Licence: Python Software Foundation License Version 2, https://docs.python.org/3/license.html. A copy is in `LICENSE-PYTHON.txt`.
- Copyright (c) 2001 Python Software Foundation. All rights reserved. The files' own author credits are kept as they are upstream, including the two authors' email addresses in the header of `argparse.py`.

The PSF licence allows copying and distributing the code, modified or not, provided the licence and copyright notice are kept, which is why the code is included here in full. The only changes are the file header lines, the cut at the end of the last file, and joining the files into one text.

`code_chunk.txt`, and the code inside `prefix_full.txt` and `prefix_tiny.txt`, stay under the PSF licence. They are not covered by this repository's MIT or CC BY 4.0 licences. `system_prompt.txt` is covered by MIT like the rest of the code.
