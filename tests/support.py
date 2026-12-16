"""Shared helpers: locating the plugins, running their scripts, controlling the
environment those scripts read.

Every script here is invoked as a subprocess rather than imported. The contract
under test is the one Claude Code actually uses — argv, stdin, environment, exit
status, and the JSON on stdout — and importing would test a Python API that no
caller has.
"""

import atexit
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

PLUGINS_DIRECTORY = REPOSITORY_ROOT / "plugins"

MARKETPLACE_FILE = REPOSITORY_ROOT / ".claude-plugin" / "marketplace.json"

# Variables the scripts read. Tests clear all of them and set back only what the
# case is about, so a value inherited from the developer's own session can never
# decide a result — a covered session running the suite would otherwise see the
# query guard stand down and every denial test pass vacuously.
CONTROLLED_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_PII_COVERED",
    "COVERED_ANTHROPIC_API_KEY",
    "CLAUDE_PLUGIN_OPTION_CONFIG_FILE",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS",
    "KNOWLEDGE_BASE_CONFIG_FILE",
    "KNOWLEDGE_BASE_ITEM_DIRECTORY",
    "KNOWLEDGE_BASE_SOURCES_FILE",
    "FATHOM_API_KEY",
    "SLACK_CLIENT_CONVERSATIONS",
    # Which warnings Python prints. A script's stderr must be empty for its run to
    # count as finished, so the filters are the interpreter's own on every machine.
    "PYTHONWARNINGS",
    "PYTHONDEVMODE",
    "PYTHONWARNDEFAULTENCODING",
)


# A knowledge base's raw intake lives under one per-user directory outside every
# repository, found from XDG_STATE_HOME, then HOME or LOCALAPPDATA. Every script
# the suite runs, in-process or not, sees a throwaway one, so no test can reach
# the developer's own intake.
SANDBOX_STATE_HOME = tempfile.mkdtemp(prefix="suite-state-")
os.environ["XDG_STATE_HOME"] = SANDBOX_STATE_HOME
atexit.register(shutil.rmtree, SANDBOX_STATE_HOME, True)

# A person's own per-knowledge-base settings, which can waive a register's session
# requirement, live under XDG_CONFIG_HOME the same way; a waiver on the
# developer's machine must never change what a test sees.
SANDBOX_CONFIGURATION_HOME = tempfile.mkdtemp(prefix="suite-configuration-")
os.environ["XDG_CONFIG_HOME"] = SANDBOX_CONFIGURATION_HOME
atexit.register(shutil.rmtree, SANDBOX_CONFIGURATION_HOME, True)

# git is asked whether intake is ignored, and the answer must come from the case's
# own .gitignore alone. A developer's ~/.gitconfig can name a global excludes file
# that ignores `inbox/` or `*.md`, and a hook running the suite inherits GIT_DIR and
# its kin, which point every git call at the wrong repository. So git reads an
# empty global configuration and no system one, the variables that locate a
# repository are dropped, and discovery stops at the temporary directory, so a
# case's directory is outside every work tree unless the case makes one.
SANDBOX_GIT_CONFIGURATION = Path(SANDBOX_CONFIGURATION_HOME) / "gitconfig"
SANDBOX_GIT_CONFIGURATION.write_text("", encoding="utf-8")
os.environ["GIT_CONFIG_GLOBAL"] = str(SANDBOX_GIT_CONFIGURATION)
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_CEILING_DIRECTORIES"] = os.path.realpath(tempfile.gettempdir())

for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
                 "GIT_PREFIX", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
    os.environ.pop(variable, None)

# A knowledge base's register is found by walking up from a directory, and a case
# builds its fixture in the temporary directory, above which another process, an
# earlier run or the developer may have left a register. The walk stops at the
# temporary directory as git's discovery does, so what a case finds is what it
# built. The variables the scripts read are dropped here too, not only from the
# environment a script is started with, so a test that calls the loader in-process
# or starts a subprocess of its own sees none of the developer's either.
os.environ["KNOWLEDGE_BASE_CEILING_DIRECTORY"] = os.path.realpath(tempfile.gettempdir())

for variable in CONTROLLED_VARIABLES:
    os.environ.pop(variable, None)

# The adapters are tested against stub servers on 127.0.0.1, reached through
# urllib, which sends every request through a proxy named in the environment and,
# on macOS, through the system's proxy settings when the environment names none.
# A proxy inherited from the developer or the runner would carry the stubs'
# traffic away, so none is named and every host bypasses one.
for variable in [name for name in os.environ if name.lower().endswith("_proxy")]:
    os.environ.pop(variable)

os.environ["no_proxy"] = os.environ["NO_PROXY"] = "*"


# Hang protection for every process a test starts and every wait on one. Nothing
# here takes a hundredth of it, so reaching it means a run hung, and the
# TimeoutExpired it raises is an error against the test, never a verdict.
HANG_TIMEOUT_SECONDS = 600


def plugin_names():
    return sorted(path.name for path in PLUGINS_DIRECTORY.iterdir() if path.is_dir())


def plugin_root(plugin):
    return PLUGINS_DIRECTORY / plugin


def script(plugin, name):
    return plugin_root(plugin) / "scripts" / name


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def environment(**overrides):
    values = {
        key: value
        for key, value in os.environ.items()
        if key not in CONTROLLED_VARIABLES
    }

    values.update({key: value for key, value in overrides.items() if value is not None})

    # A test redirecting HOME means "look at this throwaway home, not mine", and on
    # Windows `Path.home()` never consults HOME — ntpath.expanduser reads USERPROFILE,
    # then HOMEDRIVE/HOMEPATH. Left unmirrored, a script under test would read the
    # developer's real settings while the test believed it had isolated it, which is
    # the one failure mode a throwaway home exists to prevent.
    if os.name == "nt" and values.get("HOME"):
        values["USERPROFILE"] = values["HOME"]

    return values


def stub_command(path, source):
    """Writes `source` as a runnable command at `path`, and returns how to invoke it.

    A shebang is POSIX-only. Windows resolves a command name through PATHEXT and runs
    it through CreateProcess, which cannot execute an extensionless text file whatever
    its permission bits say — so a stub written the POSIX way is simply not found
    there. On Windows the Python goes into `<name>-stub.py` and a `<name>.cmd` beside
    it is what PATH resolves to; everywhere else the file itself carries the shebang.

    Returns the path a caller should invoke, which differs from `path` on Windows —
    tests that hand the stub's location to something else must use the return value.
    """
    if os.name == "nt":
        script = path.with_name(f"{path.name}-stub.py")
        script.write_text(source)

        launcher = path.with_name(f"{path.name}.cmd")
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\n')

        return launcher

    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)

    return path


def run_script(path, arguments=(), stdin="", cwd=None, **environment_overrides):
    """Runs a plugin script under this interpreter, whatever its shebang or name.

    sys.executable rather than the shebang, so the extensionless scripts run the
    same way on a machine whose `python3` differs from the one running the suite.
    """
    return subprocess.run(
        [sys.executable, str(path), *[str(argument) for argument in arguments]],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=environment(**environment_overrides),
        timeout=HANG_TIMEOUT_SECONDS,
    )


# Runs a script with one function it calls replaced by one that raises, so a test
# can see what its crash handling does without editing the shipped file. The
# exception's message stands for an intake file name, which must not reach output.
CRASH = """
import importlib, os, runpy, sys

script, target = sys.argv[1], sys.argv[2]
sys.argv = [script, *sys.argv[3:]]
sys.path.insert(0, os.path.dirname(script))


class InjectedCrash(Exception):
    pass


def crash(*arguments, **options):
    raise InjectedCrash(%r)


module_name, attribute = target.split(":")
setattr(importlib.import_module(module_name), attribute, crash)
runpy.run_path(script, run_name="__main__")
"""

CRASH_MESSAGE = "processed/CRASH-NAME-MARKER.md"


def run_crashing(path, target, arguments=(), stdin="", cwd=None, **environment_overrides):
    """`path` run as run_script runs it, with `target` ("module:function") raising
    InjectedCrash whenever it is called."""
    return subprocess.run(
        [sys.executable, "-c", CRASH % CRASH_MESSAGE, str(path), target,
         *[str(argument) for argument in arguments]],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=environment(**environment_overrides),
        timeout=HANG_TIMEOUT_SECONDS,
    )


def hook_decision(path, command, **environment_overrides):
    """The PreToolUse decision for a Bash command: 'deny', or None when it passes."""
    payload = json.dumps({"tool_input": {"command": command}})
    result = succeeded(run_script(path, stdin=payload, **environment_overrides))

    if not result.stdout.strip():
        return None

    return json.loads(result.stdout).get("hookSpecificOutput", {}).get("permissionDecision")


def succeeded(result):
    """`result`, once it is known to be a finished, quiet run.

    A hook or provisioner that crashes prints nothing on stdout, which is exactly
    what "no decision" and "nothing to say" look like. Its output is read only
    after the exit status and an empty stderr say it ran to the end."""
    if result.returncode != 0 or result.stderr:
        raise AssertionError(
            f"{result.args[1] if len(result.args) > 1 else result.args} exited "
            f"{result.returncode}, stderr: {result.stderr!r}")

    return result


def assert_crash_seen(case, result, line):
    """A run_crashing `result` failed open and said so: exit status 0, `line` alone
    on stderr, the exception's message nowhere, and succeeded() refusing it."""
    case.assertEqual(result.returncode, 0, result.stderr)
    case.assertEqual(result.stderr, line + "\n")
    case.assertNotIn("CRASH-NAME-MARKER", result.stdout + result.stderr)

    with case.assertRaises(AssertionError):
        succeeded(result)


def frontmatter(path):
    """The top-level scalar fields of a markdown file's YAML frontmatter.

    Hand-parsed rather than pulled from PyYAML: the suite must run wherever the
    plugins do, which is a bare python3 with nothing installed. Only top-level
    `key: value` lines are read, which is all an agent or command declares.
    """
    text = Path(path).read_text(encoding="utf-8")

    if not text.startswith("---\n"):
        return {}

    end = text.find("\n---", 4)

    if end == -1:
        return {}

    fields = {}

    for line in text[4:end].splitlines():
        if not line or line.startswith((" ", "\t", "-")) or ":" not in line:
            continue

        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()

    return fields
