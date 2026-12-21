#!/usr/bin/env python3
"""The receipt an adapter's finished run leaves beside what it wrote.

An adapter that advances a committed ledger has, from then on, marked items as
handled that exist only as raw files awaiting a gate, and its new watermark only
on stdout. A session that ends before gating them would leave the next one with
nothing saying so. The receipt is that record, one per source and adapter,
since two adapters can read one source (`notion_sweep.py` and `notion_export.py`
against one `notion` entry), each with its own watermark:

    <intake>/<source name>.<adapter>.run.json

the adapter being one of ADAPTERS, the word the receipt also holds.

It is written last, once the export and every raw file are in place, and only
by a run that wrote something to digest and printed a new watermark: never by
`--count-only`, by a run that says `Nothing to digest`, or by one whose gaps
withhold the watermark. It holds ids, counts, times and paths relative to the
intake directory, never a title, a subject or a person's name:

    {"source": "fathom", "adapter": "fathom", "finished": "<ISO-8601 UTC>",
     "watermark": "<what the run printed after 'New watermark: '>",
     "output": "fathom-2026-12-21.md",
     "batches": [{"name": "fathom-123", "kind": "meeting",
                  "files": ["fathom/fathom-123.md"]}]}

A batch's digest goes to `<intake>/digests/<source>/<batch name>.md`, so two
adapters sharing a source share that folder: `write` refuses a batch name
another of the source's waiting receipts already lists.

**While its own receipt exists, an adapter refuses to start**
(`refuse_while_pending`), before any request and before reading its ledger: a
second run would skip what the first one ledgered and write over its export.
Another adapter's receipt for the same source holds nothing back.
The receipt is an ordinary intake file: once its batches are integrated the
session moves it to `processed/` with them, and the refusal lifts.

`pending_runs.py` lists receipts, and `gate_prompts.py` writes a gate prompt for
each batch still awaiting its digest; both read them through `pending`.
"""

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import raw_directory  # noqa: E402 — puts the plugin's scripts/ on the path for configuration

import configuration  # noqa: E402

RECEIPT_SUFFIX = ".run.json"

ADAPTERS = ("chat", "fathom", "notion", "notion-sweep", "email")

DIGESTS_FOLDER = "digests"

AWAITING_DIGEST = "awaiting-digest"
DIGESTED = "digested"
MOVED = "moved"


@dataclass(frozen=True)
class Batch:
    """One unit for the gate: its name, which is also its digest's file stem, its
    kind (chat, meeting, pages, mail) and its raw files, as absolute paths."""
    name: str
    kind: str
    files: tuple


@dataclass(frozen=True)
class PendingBatch:
    """A batch as a receipt records it, with where its digest goes and whether it
    is there yet."""
    name: str
    kind: str
    files: tuple
    digest: Path
    status: str


@dataclass(frozen=True)
class Receipt:
    """A receipt read back: absolute paths throughout. `readable` is False for a
    file that is not a receipt this module wrote, whose other fields are empty."""
    path: Path
    source: str = ""
    adapter: str = ""
    finished: str = ""
    watermark: str = ""
    output: "Path | None" = None
    batches: tuple = ()
    readable: bool = True


def receipt_name(source_name, adapter):
    return f"{source_name}.{adapter}{RECEIPT_SUFFIX}"


def is_receipt_name(name):
    return name.endswith(RECEIPT_SUFFIX) and len(name) > len(RECEIPT_SUFFIX)


def located(source_name, adapter, start=None):
    """The absolute path of the receipt `adapter` writes for `source_name`,
    confined to the intake directory as every intake path is."""
    document, root = configuration.load(start)

    return configuration.intake_path(document, root, receipt_name(source_name, adapter))


def pending_refusal(source_name, adapter, start=None):
    """Why `adapter` may not start for `source_name`, or None: its own receipt of
    a previous run is waiting, or the receipt this run would write is in a git
    work tree that does not ignore it, which is asked before the first request
    rather than found once the run has fetched everything."""
    path = located(source_name, adapter, start)

    if path.exists():
        return (f"the previous {adapter} run's receipt {path} for {source_name} is still there: "
                "its batches "
                "await digests, or a move to processed with the receipt once they are "
                "integrated. Running again would skip what that run recorded in its ledger "
                "and write over its export. List it with pending_runs.py, finish it, then "
                "run again")

    return raw_directory.ignore_refusal(path, "the run receipt", directory=False)


def refuse_while_pending(source_name, adapter, start=None):
    refusal = pending_refusal(source_name, adapter, start)

    if refusal:
        raise configuration.ConfigurationError(refusal)


def write(source_name, adapter, watermark, output, batches, start=None, finished=None):
    """Write `source_name`'s receipt and return its path. `output` and every batch
    file are absolute paths under the intake directory; the receipt holds them
    relative to it. Raises configuration.ConfigurationError when the receipt's
    path is not one ungated text may be written to."""
    document, root = configuration.load(start)
    intake = configuration.prepare_intake_directory(document, root)
    path = configuration.intake_path(document, root, receipt_name(source_name, adapter))
    refusal = raw_directory.ignore_refusal(path, "the run receipt", directory=False) \
        or batch_name_refusal(document, root, source_name, path, batches)

    if refusal:
        raise configuration.ConfigurationError(refusal)

    content = {
        "source": source_name,
        "adapter": adapter,
        "finished": finished or utc_now(),
        "watermark": watermark,
        "output": relative(output, intake),
        "batches": [{"name": batch.name, "kind": batch.kind,
                     "files": [relative(file, intake) for file in batch.files]}
                    for batch in batches],
    }
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")

    return path


def batch_name_refusal(document, root, source_name, path, batches):
    """Why these batches would share a digest path with a batch another waiting
    receipt for the same source lists, or None."""
    taken = {batch.name for receipt in pending(document, root)
             if receipt.readable and receipt.source == source_name and receipt.path != path
             for batch in receipt.batches}
    shared = sorted(taken & {batch.name for batch in batches})

    if not shared:
        return None

    return (f"another waiting run for {source_name} already lists batch(es) {', '.join(shared)}, "
            f"whose digests would share a path under digests/{source_name}/; finish that run, "
            "or give this run's output another name")


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def relative(path, intake):
    return Path(path).resolve().relative_to(intake).as_posix()


def batch_name(path):
    """A batch named as its one raw file is: the file's stem."""
    return Path(path).stem


def digest_path(intake, source_name, name):
    return Path(intake) / DIGESTS_FOLDER / source_name / f"{name}.md"


def pending(document, root):
    """Every receipt in the knowledge base's intake directory, oldest name first."""
    intake = configuration.intake_directory(document, root)

    if not intake.is_dir():
        return []

    paths = sorted(path for path in intake.iterdir()
                   if is_receipt_name(path.name) and path.is_file())

    return [read(path, intake) for path in paths]


def read(path, intake):
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        source = content["source"]

        return Receipt(
            path=path,
            source=source,
            adapter=content["adapter"],
            finished=content["finished"],
            watermark=content["watermark"],
            output=intake / content["output"],
            batches=tuple(read_batch(batch, intake, source) for batch in content["batches"]),
        )

    except (OSError, ValueError, KeyError, TypeError):
        return Receipt(path=path, readable=False)


def read_batch(batch, intake, source_name):
    name = batch["name"]
    files = tuple(intake / file for file in batch["files"])
    digest = digest_path(intake, source_name, name)

    return PendingBatch(name=name, kind=batch["kind"], files=files, digest=digest,
                        status=batch_status(files, digest))


def batch_status(files, digest):
    """`digested` once the digest is there (a gate writes no unreleased digest);
    `moved` when none of the raw files is left where the run wrote it, as after a
    move to processed; otherwise `awaiting-digest`."""
    if digest.exists():
        return DIGESTED

    if files and not any(file.exists() for file in files):
        return MOVED

    return AWAITING_DIGEST
