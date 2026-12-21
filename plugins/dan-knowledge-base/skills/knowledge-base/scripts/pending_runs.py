#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
# Run with `uv run`, like every script the skill has a session run. It makes no
# request, but the floor is the adapters' own so one rule covers them all. The
# code itself stays importable by 3.9, which the test suite may run it under.
"""List the adapter runs whose receipts are still in the intake directory.

    uv run pending_runs.py [--json]

For the knowledge base around the working directory, each receipt an adapter
left (`run_receipts.py`) is one line, then one indented line per batch:

    <source>\t<adapter>\t<watermark>\t<output>
      <batch>\t<kind>\t<status>\t<digest path>

Two adapters can read one source, each with its own receipt and watermark, so a
run is named by both.

`status` is `awaiting-digest`, `digested` once the batch's digest exists (a gate
writes no digest it has not released), or `moved` once none of the batch's raw
files is left where the run wrote it. The watermark is the one the run printed:
the one to write for that source's adapter once its batches are integrated. A receipt
that cannot be read is `<receipt path>\tunreadable`. With none it prints
`no pending runs`. `--json` prints the same as one JSON list.

It opens no raw file and prints only ids, paths and the run's own times, so a
session runs it directly. It exits 0 whatever it finds, and 1 only outside a
knowledge base.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_receipts  # noqa: E402

import configuration  # noqa: E402

NONE_PENDING = "no pending runs"


def receipt_lines(receipt):
    if not receipt.readable:
        return [f"{receipt.path}\tunreadable"]

    return [f"{receipt.source}\t{receipt.adapter}\t{receipt.watermark}\t{receipt.output}",
            *(f"  {batch.name}\t{batch.kind}\t{batch.status}\t{batch.digest}"
              for batch in receipt.batches)]


def receipt_record(receipt):
    if not receipt.readable:
        return {"receipt": str(receipt.path), "unreadable": True}

    return {
        "receipt": str(receipt.path),
        "source": receipt.source,
        "adapter": receipt.adapter,
        "finished": receipt.finished,
        "watermark": receipt.watermark,
        "output": str(receipt.output),
        "batches": [{"name": batch.name, "kind": batch.kind, "status": batch.status,
                     "digest": str(batch.digest), "files": [str(file) for file in batch.files]}
                    for batch in receipt.batches],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the runs as one JSON list")
    arguments = parser.parse_args(argv)

    try:
        document, root = configuration.load()
        receipts = run_receipts.pending(document, root)

    except configuration.ConfigurationError as error:
        print(f"pending_runs: {error}", file=sys.stderr)

        return 1

    if arguments.json:
        print(json.dumps([receipt_record(receipt) for receipt in receipts], indent=2))

    elif receipts:
        print("\n".join(line for receipt in receipts for line in receipt_lines(receipt)))

    else:
        print(NONE_PENDING)

    return 0


if __name__ == "__main__":
    run_receipts.raw_directory.utf8_streams()
    sys.exit(main())
