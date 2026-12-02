---
description: Scaffold a knowledge-base repo — layout, gitignore, register, watermarks
---

Set up a knowledge base in the current repository, one step at a time. Do every
step you can yourself; stop and ask only where the answer is the user's to give.

Read `${CLAUDE_PLUGIN_ROOT}/skills/knowledge-base/SKILL.md` first if it is not
already in context — the layout and the reasoning are there; this command only
sequences the work.

1. **Check what already exists.** Run
   `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/scaffold.py" --dry-run` and read what
   it reports; it creates nothing on this pass. If a `.knowledge-base.json`
   already exists, this repo is already a knowledge base — say so, show what it
   declares, and offer `/dan-knowledge-base:add-source` instead.

2. **Confirm the layout.** Raw intake goes outside the repository, to
   `<intake home>/<name>/` with `processed/` inside it, the name being the
   repository directory's (the dry run prints the full path); notes go to
   `notes/`, with watermarks at `notes/.sync-state`. Ask only if the repo
   already has a conflicting structure worth preserving. When the dry run
   refuses the intake folder because another knowledge base claimed it, or it
   holds files and no claim, choose another name and pass it as
   `--intake-name <name>` to both runs. Otherwise take the defaults and say what
   you took.

3. **Create it.** If the folder is not a git repository yet, run `git init`
   first: the gitignore rules the scaffold writes mean nothing outside one.
   Then re-run `scaffold.py` without `--dry-run`. It writes the
   directories, the intake folder outside the repository (readable by you
   alone), the `.gitignore` entries, an empty watermark file, and a
   `.knowledge-base.json` declaring no sources. It never overwrites: anything
   already present is reported and left alone.

4. **Verify intake is outside the repository.** The failure here is committing
   the material the whole pattern exists to keep out, so prove it: run
   `python3 "${CLAUDE_PLUGIN_ROOT}/skills/knowledge-base/scripts/raw_directory.py"`
   from the repository and confirm the path it prints is not inside it. A
   register that keeps intake in the repository instead is proved with
   `git -C <repo> check-ignore -v inbox/probe.txt`, which must report the rule.

5. **Write the register's prose half.** Add a `## Sources` section to the repo's
   `CLAUDE.md` (creating it if absent) stating that `.knowledge-base.json` holds
   every value a script reads, this section holds the reasoning, and neither
   restates the other. Leave it otherwise empty; `add-source` fills it in.

6. **Name the menu, once**, so the option is known without being raised again:

   - **`email`** — sweeps a sender whitelist for meeting recaps and similar.
     Needs `uv` and a mail MCP server already signed in, whose token cache it
     borrows read-only.
   - **`chat`** — sweeps every conversation you are a member of, one raw file
     per conversation. Needs `uv`, the bundled `slack-client`, and a session
     captured by its `login`, which fetches its own browser. It authenticates as
     you, not as an app — read `references/chat-sources.md` before adopting it.
   - **`fathom`** — exports the meeting summaries a Fathom API key can see,
     one raw file per meeting, and skips every meeting with an invitee
     from a domain the register excludes. Needs `python3` and a key, stored
     once with the plugin's `scripts/fathom_credential.py`.
   - **No adapter** — a source the model queries directly through its MCP
     server or CLI. The right default for anything with a server-side watermark
     filter; nothing to install.

   Then stop. Do not add a source unasked.

7. **Close** with what exists, what is gitignored, and how a sync is started —
   asking a session working in this repo to "sync the knowledge base", which
   commits the result and leaves the push to them. Then the two next steps:
   `/dan-knowledge-base:add-source` to declare a live source, or drop a file
   into the intake directory named `YYYYMMDD_<source>-<id>.ext`, its title on
   its first line, and ask for that first sync.
