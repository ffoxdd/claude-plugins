#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["msal", "requests", "cryptography"]
# ///
"""Collect new digest emails from configured senders into one intake file.

The `email` adapter. Written for meeting-recap mail — Fathom, Grain, Otter, Gong
and their kind all send one summary per attendee — but nothing here knows which
vendor it is talking to. Senders, the marker that ends the useful half of a body,
and the phrases that identify one by shape are all read from the register.

Authenticates by **reusing a mail MCP server's existing MSAL token cache**, found
and opened the way that server does on each platform (`mail_cache`), so it
needs no app registration of its own, no separate consent, and no credential to
rotate. It only ever reads, and it never writes that cache back — this process is
a guest in another tool's credential store, and a partial write would break the
owner's sign-in. Not persisting a rotated refresh token costs one extra refresh
next run.

Fetching every copy's body is free in the way that matters: bodies are truncated
and deduplicated here, before anything reaches a model, so the duplicate copies a
vendor sends one-per-attendee cost network time rather than context.

Deduplication only reaches copies landing in one window, so the run also keeps a
ledger of meetings already delivered and labels a returning one. The label
deliberately does not ask for a textual diff: two attendees' copies are
independently generated prose, so they disagree in wording wherever they agree in
substance, and a line diff reports almost everything changed. What the label
carries is the fact of recurrence, the date, and where the earlier copy went — so
the comparison can be made against the distilled notes, which is the only place
the earlier meeting still exists in a form worth comparing to.

Nothing sensitive reaches a session merely from running this. Stdout and stderr
carry the output path, counts, opaque meeting keys and the new watermark, never
a meeting title, a subject or an address: a title can name a person. Every title,
subject and address the run has something to say about goes into the output
file, which must lie under the register's intake directory and, inside a work
tree, be git-ignored (`raw_directory.py`), so a gate stands between it and the
session like any other intake. Under the intake directory the run writes
nothing but that file, whose name the caller chooses, and, when the file holds a
recap or a notice, its receipt (`run_receipts.py`), before the ledger; no run
starts while its own receipt for the source is there.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

# Guarded so the parsing logic below — titles, meeting dates, dedup keys, sender
# matching — can be imported and tested by a bare `python3`, which is what the
# test suite runs. Under `uv run` both are present; a real fetch attempted
# without them fails in `acquire_access_token` with a sentence rather than an
# ImportError traceback.
try:
    import msal
    import requests

except ImportError:
    msal = requests = None

# The register and its loader live at the plugin root, beside the provisioner
# that also reads them. This file sits at
# <plugin>/skills/knowledge-base/scripts/, so the shared module is three levels
# up — a fixed offset inside one shipped subtree, not a guess about the install.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import configuration
import file_modes
import mail_cache
import raw_directory
import run_receipts

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
PAGE_SIZE = 50
SCOPES = ["Mail.Read"]

DEFAULT_RETENTION_DAYS = 180

# The listing step touches every message received since the watermark before the
# sender whitelist narrows it, so a watermark left behind for months — a long
# absence, a stale register — turns a sync into a mailbox-wide scan nobody asked
# for. A window older than this is refused rather than clamped: clamping would
# silently skip the gap, which is the failure watermark discipline exists to
# prevent. The register's `max_lookback_days` overrides the default; ninety days is
# the widest first import a knowledge-base kit will seed, so the two agree.
DEFAULT_MAX_LOOKBACK_DAYS = 90

# Long-form English dates. A vendor writing them another way needs this pattern
# extended rather than worked around: the meeting's own date is the dedup key, so
# failing to read it merges or splits meetings silently.
MEETING_DATE_PATTERN = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|"
    r"November|December)\s+(\d{1,2}),\s+(\d{4})\b"
)

# Two shapes seen across vendors: a quoted subject, and a "shared a recap of X"
# forward. A sender whose subjects differ declares its own `title_patterns`.
DEFAULT_TITLE_PATTERNS = (
    r'Recap for\s*"([^"]+)"',
    r"shared a recap of\s+(.+?)\s*$",
)


class SweepError(Exception):
    """A condition that should stop the sweep rather than produce a partial answer."""


def graph_settings(source):
    return source.get("graph", {})


def read_token_cache(graph):
    """Load the mail MCP server's MSAL cache, from wherever that server put it:
    its per-platform config directory, encrypted, with the key in the system
    credential store or beside the file; or the plain `~/.config` file of an
    older version or a custom cache command. The register's `credential_cache`
    is consulted first when it names one."""
    try:
        text = mail_cache.load(graph)

    except mail_cache.CacheError as error:
        raise SweepError(str(error)) from None

    cache = msal.SerializableTokenCache()
    cache.deserialize(text)

    return cache


def acquire_access_token(graph):
    if msal is None or requests is None:
        raise SweepError(
            "msal and requests are unavailable, so this was not run under `uv`. "
            "Invoke it as `uv run <path>/email_sweep.py …` — the inline dependency "
            "block is what installs them."
        )

    client = graph.get("client_id")
    tenant = graph.get("tenant_id")

    if not client or not tenant:
        raise SweepError(
            "the register's email source declares no graph.client_id / graph.tenant_id. "
            "Both are the mail MCP server's own values — the cache was minted for that "
            "client, and a different one cannot refresh it."
        )

    application = msal.PublicClientApplication(
        client,
        authority=f"https://login.microsoftonline.com/{tenant}",
        token_cache=read_token_cache(graph),
    )
    accounts = application.get_accounts()

    if not accounts:
        raise SweepError("the MSAL cache holds no account; sign the mail MCP server in again")

    result = application.acquire_token_silent(SCOPES, account=accounts[0])

    if not result or "access_token" not in result:
        description = (result or {}).get("error_description", "no token returned")
        raise SweepError(
            f"silent token acquisition failed: {description}\n"
            "If this mentions AADSTS65001, a scope is un-consented rather than the token "
            "being expired — re-running a device-code login will not fix it."
        )

    return result["access_token"]


def request_graph(access_token, url, prefer_plain_text=False):
    headers = {"Authorization": f"Bearer {access_token}"}

    if prefer_plain_text:
        headers["Prefer"] = 'outlook.body-content-type="text"'

    response = requests.get(url, headers=headers, timeout=30)

    if response.status_code != 200:
        raise SweepError(f"Graph returned HTTP {response.status_code}: {response.text[:200]}")

    return response.json()


def list_messages_since(access_token, watermark):
    """Every message received after the watermark, following pagination.

    Filtering on receivedDateTime is watermark-native — one pass, across all
    folders, nothing returned that was already processed. Deliberately not a
    `$search` for the sender: a KQL `from:` query cannot combine with `$filter`
    or `$orderby`, so it would return that sender's whole mailbox history in
    arbitrary order. The sender is matched client-side instead, which also keeps
    the local-part robustness a domain match is chosen for.

    Graph reports receivedDateTime rounded to the second but filters on the
    stored sub-second value, so a message received at 17:32:05.372Z is reported
    as 17:32:05Z and then matches `gt 17:32:05Z` on every subsequent run.
    Dropping messages whose reported second equals the watermark is what stops
    each cycle's boundary message being redelivered forever.
    """
    selected = "id,subject,from,receivedDateTime,bodyPreview"
    url = (
        f"{GRAPH_ROOT}/me/messages"
        f"?$filter=receivedDateTime%20gt%20{quote(watermark)}"
        f"&$orderby=receivedDateTime%20desc&$select={selected}&$top={PAGE_SIZE}"
    )

    messages = []

    while url:
        payload = request_graph(access_token, url)
        messages.extend(payload.get("value", []))
        url = payload.get("@odata.nextLink")

    return [message for message in messages if message["receivedDateTime"] > watermark]


def lookback_refusal(watermark, max_lookback_days, allowed):
    """Why a sweep from this watermark will not run, or None when it will.

    A refusal names the two deliberate ways forward — a narrower watermark with the
    skipped gap written down, or the flag — because the one thing it must not do is
    choose for the caller: a gap advanced over silently looks exactly like a gap
    that was read."""
    if allowed:
        return None

    try:
        since = datetime.fromisoformat(watermark.replace("Z", "+00:00"))

    except ValueError:
        return None  # an unparseable watermark fails later, with Graph's own message

    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)

    age = datetime.now(timezone.utc) - since

    if age.days <= max_lookback_days:
        return None

    return (
        f"the watermark {watermark} is {age.days} days back, past the register's "
        f"max_lookback_days of {max_lookback_days}; a window that wide lists every "
        "message in it before the whitelist narrows it. Either advance the watermark "
        "to a deliberate start and record the skipped gap in the sync notes, or pass "
        "--allow-backfill to sweep the whole window on purpose."
    )


def sender_address(message):
    return ((message.get("from") or {}).get("emailAddress") or {}).get("address", "").lower()


def matching_sender(message, senders):
    """The register entry this message came from, or None.

    Returns the entry rather than a boolean because the body marker and the title
    patterns are per-sender: which vendor sent it decides how it is parsed.
    """
    address = sender_address(message)

    for sender in senders:
        value = (sender.get("value") or "").lower()

        if not value:
            continue

        if sender.get("match", "domain") == "address":
            if address == value:
                return sender

        elif address.endswith(f"@{value}") or address.endswith(f".{value}"):
            return sender

    return None


def looks_like_digest(message, signatures):
    haystack = f"{message.get('subject', '')} {message.get('bodyPreview', '')}".lower()

    return any(signature.lower() in haystack for signature in signatures)


def find_sender_drift(messages, senders, signatures):
    """Report digest-shaped mail from an unexpected sender rather than dropping it.

    A sender whitelist cannot notice a vendor moving domains, which would
    otherwise look exactly like a quiet week — silent, not loud. This is the net
    under that.
    """
    return [
        f"digest-shaped mail from unrecognized {sender_address(message)}: "
        f"{message.get('subject', '(no subject)')!r}"
        for message in messages
        if looks_like_digest(message, signatures) and not matching_sender(message, senders)
    ]


def title_patterns(sender):
    return [
        re.compile(pattern, re.IGNORECASE)
        for pattern in sender.get("title_patterns") or DEFAULT_TITLE_PATTERNS
    ]


def has_recap_title(message, sender):
    subject = message.get("subject") or ""

    return any(pattern.search(subject) for pattern in title_patterns(sender))


def split_by_title(candidates):
    """A whitelisted sender's mail that carries no recap title — the vendor's
    marketing, a recording-access notice — set aside rather than parsed as a
    meeting. The title patterns are already the adapter's definition of a recap,
    so no second whitelist is needed; what is set aside is reported by subject,
    so a recap whose subject changed shape is noticed rather than lost."""
    recaps = [(message, sender) for message, sender in candidates if has_recap_title(message, sender)]
    others = [(message, sender) for message, sender in candidates if not has_recap_title(message, sender)]

    return recaps, others


def extract_meeting_title(message, sender):
    subject = message.get("subject") or ""

    for pattern in title_patterns(sender):
        found = pattern.search(subject)

        if found:
            return " ".join(found.group(1).split())

    return " ".join(subject.split()) or "(untitled meeting)"


def extract_meeting_date(body, marker):
    """The meeting's own date, taken from past the marker where there is one.

    Received-date is not meeting-date — a share-a-recap feature can deliver an
    old meeting long after the fact, and the dedup key must not confuse the two.
    The region past the marker is searched first because the summary half can
    itself mention a date ("deploys August 10, 2026"), which would otherwise win
    on a whole-body search and key the meeting to the wrong day.
    """
    regions = [body]

    if marker:
        _, _, footer = body.partition(marker)
        regions = [footer, body]

    for region in regions:
        found = MEETING_DATE_PATTERN.search(region)

        if found:
            month, day, year = found.groups()

            return datetime.strptime(f"{month} {day} {year}", "%B %d %Y").strftime("%Y-%m-%d")

    return None


def summarize_body(body, marker):
    if not marker:
        return body.strip()

    return body.split(marker)[0].strip()


def fetch_digest(access_token, message, sender):
    payload = request_graph(
        access_token,
        f"{GRAPH_ROOT}/me/messages/{message['id']}?$select=body",
        prefer_plain_text=True,
    )
    body = ((payload.get("body") or {}).get("content")) or ""
    marker = sender.get("body_ends_at")

    return {
        "title": extract_meeting_title(message, sender),
        "meeting_date": extract_meeting_date(body, marker),
        "received": message["receivedDateTime"],
        "summary": summarize_body(body, marker),
    }


LEDGER_KEY_PATTERN = re.compile(r"[0-9a-f]{64}")


def meeting_identity(digest):
    """Identify the meeting a copy is a copy of.

    Title plus the meeting's own date, so two same-titled standups on different
    days stay separate while six copies of one standup collapse. Falls back to
    the received date only when the body carried no meeting date, which keys the
    copy to the wrong day but never merges two distinct meetings.
    """
    return f"{digest['title'].lower()}|{digest['meeting_date'] or digest['received'][:10]}"


def hashed(identity):
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def meeting_key(digest):
    """The meeting's identity as a SHA-256, which is what the ledger is keyed by
    and what stdout names a meeting by. The ledger is committed, and a title can
    name a person, so no title is written there or printed."""
    return hashed(meeting_identity(digest))


def ledger_key(key):
    """A ledger key in the hashed form. A key written before the ledger was
    hashed is the identity itself, so hashing it gives the key its meeting has
    now, and the earlier record still matches."""
    return key if LEDGER_KEY_PATTERN.fullmatch(key) else hashed(key)


def short_key(key):
    return key[:12]


def deduplicate(digests):
    """Collapse the one-copy-per-attendee sends by meeting, not by email."""
    unique = {}
    duplicates = 0

    for digest in sorted(digests, key=lambda digest: digest["received"]):
        key = meeting_key(digest)

        if key in unique:
            duplicates += 1
            continue

        unique[key] = digest

    return list(unique.values()), duplicates


def read_ledger(path):
    """Meetings already delivered by an earlier run, keyed as `meeting_key` keys.

    Within one window, `deduplicate` collapses the per-attendee copies. Across
    windows it cannot: once a watermark falls between two copies, the second run
    sees only its own — and the copies are not interchangeable, since two
    attendees' summaries routinely cover different parts of the same meeting. So
    the ledger exists to say "you have had this meeting before", not to suppress
    it.

    An unreadable ledger degrades to an empty one and warns: losing the label for
    one run is a smaller failure than aborting a sweep that otherwise worked.
    Every key is read in its hashed form (`ledger_key`), so the next write leaves
    no title in the file.
    """
    if not path.exists():
        return {}

    try:
        entries = json.loads(path.read_text(encoding="utf-8"))

    except (OSError, json.JSONDecodeError) as error:
        print(f"email_sweep: ignoring unreadable ledger at {path} ({type(error).__name__})",
              file=sys.stderr)

        return {}

    return {ledger_key(key): entry for key, entry in entries.items()}


def find_returning(digests, ledger):
    return [(digest, ledger.get(meeting_key(digest))) for digest in digests]


def extended_ledger(ledger, digests, intake_file, retention_days):
    """The ledger with this run's meetings recorded and stale entries dropped.

    A meeting keeps the *first* copy's details, so a label always names the
    earliest delivery rather than the previous one.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).strftime("%Y-%m-%d")
    extended = {
        key: entry
        for key, entry in ledger.items()
        if entry.get("meeting_date", "9999-12-31") >= cutoff
    }

    for digest in digests:
        key = meeting_key(digest)

        if key not in extended:
            extended[key] = {
                "meeting_date": digest["meeting_date"] or digest["received"][:10],
                "first_seen": digest["received"],
                "intake_file": Path(intake_file).name,
            }

    return extended


def render_returning_notice(entry):
    return [
        "> [!important] Already distilled in an earlier sync — read it against the notes.",
        f"> A copy of this meeting was delivered on {entry['first_seen']}"
        f" in `{entry['intake_file']}`.",
        "> Two attendees' copies summarize different parts of the same meeting, so this is"
        " likely to carry ground the first one missed. Distil it normally and expect to add;"
        " skipping it as a duplicate is the failure mode this notice exists to prevent.",
        "",
    ]


def notice_lines(set_aside, drift, unexpected_senders):
    """What the run set aside or noticed, with the subjects and addresses that say
    why. They are written into the intake file rather than printed, since a
    subject can name a person; stdout and stderr carry only the counts."""
    lines = []

    if set_aside:
        lines += ["## Set aside — whitelisted sender, no recap title", "",
                  "A recap whose subject changed shape would land here; widen the sender's",
                  "`title_patterns` if one did.", ""]
        lines += [f"- {sender_address(message)}: {message.get('subject', '(no subject)')!r}"
                  for message, _ in set_aside]
        lines.append("")

    if drift:
        lines += ["## Possible sender drift — confirm and widen the register", ""]
        lines += [f"- {note}" for note in drift]
        lines.append("")

    if unexpected_senders:
        lines += ["## Sender differs from the register's baseline", ""]
        lines += [f"- {address}" for address in unexpected_senders]
        lines.append("")

    return lines


def render(paired, watermark, notices=()):
    lines = [
        f"# Meeting recaps — {datetime.now(timezone.utc).strftime('%Y-%m-%d')}",
        "",
        f"Digests received after `{watermark}`, deduplicated by meeting and truncated to",
        "the summary half. Collected mechanically by the knowledge-base email adapter.",
        "",
    ]

    for digest, earlier in sorted(paired, key=lambda pair: pair[0]["received"]):
        lines += [
            f"## {digest['title']} — {digest['meeting_date'] or 'date not found in body'}",
            "",
            f"*Digest email received {digest['received']}.*",
            "",
        ]

        if earlier:
            lines += render_returning_notice(earlier)

        lines += [digest["summary"], ""]

    return "\n".join(lines + list(notices))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("watermark", help="ISO-8601 UTC; collect mail received after this")
    parser.add_argument("output", help="path to write the intake file to, under the intake "
                                       "directory")
    parser.add_argument("--source", default="email", help="register entry to read (default: email)")
    parser.add_argument("--ledger", type=Path, help="override the register's ledger path")
    parser.add_argument(
        "--allow-backfill",
        action="store_true",
        help="sweep a window older than the register's max_lookback_days, deliberately",
    )
    arguments = parser.parse_args(argv)

    try:
        document, root = configuration.load()
        source = configuration.source(arguments.source)
        output = raw_directory.output_checked(arguments.output)
        run_receipts.refuse_while_pending(arguments.source, "email")

    except configuration.ConfigurationError as error:
        print(f"email_sweep: {error}", file=sys.stderr)

        return 1

    senders = source.get("senders") or []

    if not senders:
        print(
            f"email_sweep: the register's {arguments.source!r} source declares no senders, "
            "so there is nothing to sweep. A whitelist is what makes mail tractable — "
            "without one every message would need judging for relevance.",
            file=sys.stderr,
        )

        return 1

    too_far = lookback_refusal(
        arguments.watermark,
        source.get("max_lookback_days", DEFAULT_MAX_LOOKBACK_DAYS),
        arguments.allow_backfill,
    )

    if too_far:
        print(f"email_sweep: {too_far}", file=sys.stderr)

        return 1

    signatures = source.get("shape_signatures") or []
    ledger_path = arguments.ledger or configuration.path_within(
        root, source.get("ledger", "notes/.delivery-ledger")
    )

    try:
        access_token = acquire_access_token(graph_settings(source))
        messages = list_messages_since(access_token, arguments.watermark)
        drift = find_sender_drift(messages, senders, signatures)
        whitelisted = [
            (message, matching_sender(message, senders))
            for message in messages
            if matching_sender(message, senders)
        ]
        candidates, set_aside = split_by_title(whitelisted)
        digests, duplicates = deduplicate(
            [fetch_digest(access_token, message, sender) for message, sender in candidates]
        )

    except SweepError as error:
        print(f"email_sweep: {error}", file=sys.stderr)

        return 1

    ledger = read_ledger(ledger_path)
    paired = find_returning(digests, ledger)
    unexpected_senders = senders_off_baseline(whitelisted, senders)
    notices = notice_lines(set_aside, drift, unexpected_senders)
    advanced = max(
        (message["receivedDateTime"] for message, _ in whitelisted),
        default=arguments.watermark,
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        render(paired, arguments.watermark, notices),
        encoding="utf-8",
        errors="replace",
    )

    # The receipt goes once the intake file exists and before the ledger, so a
    # crash between them leaves a receipt and an unmoved ledger, never a meeting
    # marked delivered that nothing records as awaiting its digest.
    try:
        write_receipt(arguments.source, advanced, output, digests or notices)

    except configuration.ConfigurationError as error:
        print(f"email_sweep: {error}; the ledger and watermark were not advanced",
              file=sys.stderr)

        return 1

    ledger_path.write_text(
        json.dumps(
            extended_ledger(
                ledger,
                digests,
                output,
                source.get("ledger_retention_days", DEFAULT_RETENTION_DAYS),
            ),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    print(output)
    print(
        f"{len(digests)} meetings from {len(candidates)} emails "
        f"({duplicates} duplicate copies collapsed); {len(messages)} scanned"
    )

    report_returning(paired)

    if set_aside:
        print(f"{len(set_aside)} from whitelisted senders carried no recap title and were set "
              "aside; the intake file lists them")

    print(f"New watermark: {advanced}")

    if unexpected_senders:
        print(f"\n{len(unexpected_senders)} sending address(es) differ from the register's "
              "baseline; the intake file names them", file=sys.stderr)

    if drift:
        print(f"\n{len(drift)} digest-shaped message(s) from unrecognized senders: possible "
              "sender drift; the intake file names them", file=sys.stderr)

    return 0


def write_receipt(source_name, watermark, output, anything_to_digest):
    """The run's receipt, its one batch the intake file, written only when that
    holds a recap or a notice to read."""
    if anything_to_digest:
        run_receipts.write(source_name, "email", watermark, output,
                           [run_receipts.Batch(run_receipts.batch_name(output), "mail", (output,))])


def report_returning(paired):
    """Name each meeting already distilled by its key, never its title."""
    returning = [(digest, earlier) for digest, earlier in paired if earlier]

    if not returning:
        return

    print(
        f"{len(returning)} already distilled in an earlier sync — "
        "read against the notes, don't skip as duplicates:"
    )

    for digest, earlier in returning:
        print(
            f"  - meeting {short_key(meeting_key(digest))} — first delivered "
            f"{earlier['first_seen']} in {earlier['intake_file']}"
        )


def senders_off_baseline(candidates, senders):
    """The sending addresses, when any differs from the one the register recorded.

    A vendor changing its local-part is harmless for a domain match and worth
    knowing about anyway: it is the cheapest early warning that the sender is
    being reorganized, and the register's baseline is what makes it visible.
    """
    baseline = {
        (sender.get("observed") or "").lower() for sender in senders if sender.get("observed")
    }
    observed = sorted({sender_address(message) for message, _ in candidates})

    if observed and baseline and set(observed) - baseline:
        return observed

    return []


def utf8_streams():
    """Claude Code reads stdout and stderr as UTF-8; left to the locale, a Windows
    Python would encode them with the console code page and raise on the first
    character it lacks — a bullet, an em dash, an emoji in a page title."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    utf8_streams()
    file_modes.owner_only()
    sys.exit(main())
