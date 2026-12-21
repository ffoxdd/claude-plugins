---
description: Fix the prerequisites for the sources this knowledge base declares
---

Walk the user through the prerequisites for **the sources this knowledge base
already declares** — never for sources it doesn't. Do every check yourself; for
the steps only the user can perform, give the exact command and wait for them
to confirm before moving on.

1. **Read what is declared.** Run
   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/provision.py"` and read its notes.
   Each note becomes a step below. If it prints nothing, everything it can
   see is set up, which leaves what only this session can: when the register
   declares the `chat` adapter, do steps 2 and 7; when a source declares
   `requires.skills` or `requires.mcp`, do step 6; when neither holds, say
   everything is set up and stop. If it reports no register at
   all, this is not a knowledge base: offer `/dan-knowledge-base:init`.

2. **Resolution**, if the register declares the `chat` adapter. Run
   `command -v slack-client` yourself: provisioning runs in a hook, whose
   environment is not the one your Bash tool uses, so only a call from here
   answers the question. Expect a path inside this plugin's `bin/`, which
   Claude Code puts on PATH for every installed plugin. If it resolves
   somewhere else, that is someone's own copy standing in for the shipped one —
   show both paths and let them decide; do not remove theirs. If it resolves
   to nothing, the plugin is not installed in this session; have them check
   `/plugin` rather than adding a symlink that goes stale at the next version.

3. **`uv`.** Every adapter, the tools the skill runs beside them, and the
   bundled `slack-client` are `uv run` scripts that declare their own Python and
   dependencies inline, so none of them works without it. Nothing here
   installs it; give them Astral's own installer —
   `curl -LsSf https://astral.sh/uv/install.sh | sh` on macOS and Linux,
   `powershell -c "irm https://astral.sh/uv/install.ps1|iex"` on Windows — and
   re-check with `uv --version`.

4. **The chat adapter's one-off setup**, if the register declares it, in this
   order — each step's failure looks like the previous step's success:

   - `slack-client login` — needs Google Chrome installed. It opens an ordinary
     Chrome window with nothing driving it, waits for the user to sign in, in
     whatever tab or popup sign-in leads to, and only then reads the session
     into `~/.cache/slack-client/session.json`. (A browser driven during
     sign-in is what Slack's bot check refuses, with a captcha that never
     completes.) Chrome keeps its profile in
     `~/.cache/slack-client/browser-profile`, so a later login often finds it
     still signed in. That profile runs with device-bound session credentials
     off: with them on, Slack ties the cookie to that Chrome and refuses it
     from the client (`dbsc_cookie_invalid`). The login tries the session
     before saving it, so a refused cookie fails there, not at the next read. Needs a desktop session;
     a headless container or GUI-less WSL cannot complete it. Only
     they can do this, and from **inside a Claude Code session** —
     `! slack-client login` — since the launcher is on PATH only there. Say
     plainly what it captures: a credential as sensitive as their Slack login,
     local-only, never to be committed or copied into a secret manager.
   - Confirm with a read-only call that touches no content, e.g.
     `slack-client memberships`.

5. **The email adapter's credential**, if the register declares it. It borrows
   a mail MCP server's existing token cache, so the fix is to sign in through
   that server once and re-run the check. A cache that is present but rejected
   is an **expired** credential, not a missing one — the remedy is a fresh
   sign-in. Say which of the two you are looking at.

   The cache lives where `@softeria/ms-365-mcp-server` puts it on this
   platform — `%APPDATA%\ms-365-mcp-server` on Windows, `~/Library/Application
   Support/ms-365-mcp-server` on macOS, `~/.config/ms-365-mcp-server` on Linux
   — as an encrypted `.token-cache.json` whose key is in the system credential
   store, or in `.cache-key` beside it where that store was unusable. The
   adapter reads all of that itself; nothing is copied or exported, and a
   register names `graph.credential_cache` only for a server pointed somewhere
   else (`MS365_MCP_AUTH_CACHE_COMMAND`, say). "No key opens it" after a
   sign-in means the server encrypted under a key this machine no longer
   holds: sign in once more and it re-encrypts.

   **The notion adapter's credential** works the same way: it borrows the Notion
   MCP server's token from Claude Code's config, so the fix for "no Notion token"
   is adding that server at user scope. A token that is present but rejected
   (401) means the integration was revoked or rotated, so it needs a new token
   in the MCP server's config. A 404 on a listed location means the page is not
   shared with that integration, and the fix is in Notion's own sharing
   settings. Never print the token to check it.

   **The fathom adapter's credential** is its own, since there is no other
   tool's to borrow: a Fathom API key, generated under Fathom's settings, which
   sees the meetings its owner recorded and the ones shared with them. The
   adapter reads `FATHOM_API_KEY` first, then the key file the source names
   under `credential.key_file`, `~/.config/fathom/api-key` by default. For "no
   Fathom API key", have the user run, **in a terminal of their own**, not
   through your Bash tool:

   ```
   python3 "<plugin root>/scripts/fathom_credential.py"
   ```

   with this plugin's root written out in full, and `--key-file <path>` added if
   the register names another file. It asks for the key without echoing it,
   writes the file readable by its owner alone, and prints only the path; it runs
   the same on Windows. A key file others can read is refused on macOS and
   Linux, and the fix is `chmod 600` on it. A key present but rejected (401)
   was revoked or rotated, and needs storing again. Storing a key needs no
   `uv`, only `python3`; the adapter that reads it runs under `uv`. Never print the key, read the key file, or echo the variable to
   check it: `provision.py` answers whether one is usable.

6. **What the sources need that only the session can see.** For every source
   whose entry carries `requires.skills`, check your own skill list for each
   skill named: one that is absent means the plugin carrying it, usually the
   organization's kit, is not installed here, and a sync skips that source
   until it is. Name the skill and the notes the source feeds. For every source whose entry
   carries `requires.mcp`, check your own tool list for that server's tools —
   you are the only checker that can see them, which is why provisioning says
   nothing about these. A server that is present needs no comment. One that is
   absent means that source cannot sync at all: name it, say which notes it
   feeds so the cost of leaving it is visible, and point them at `/mcp` to add
   it. Do not offer to reach the source another way; a source that quietly
   changes how it is read stops matching everything the register records about
   it.

7. **Permissions.** None to add — say so and move on. A PreToolUse hook in this
   plugin approves the `slack-client` listings, which print no message. Everything
   else prompts, deliberately: `history` and `replies` print message text into the
   session, `login` waits on a person, and a chained call could reach anything.
   A `Bash(slack-client *)` allow entry approves `history` as well; offer to
   remove it.

8. **Re-run `provision.py`.** Silence, with nothing left absent at step 6, is
   the confirmation. Then offer, without
   running it unbidden, a first sync against a deliberately recent watermark so
   the initial run is small rather than a backfill of all history — started by
   asking "sync the knowledge base".

Close with what is configured, what remains, and — for anything still unset —
that the next sync will skip that source and record the skip in the watermarks,
so the gap stays visible in the repo.
