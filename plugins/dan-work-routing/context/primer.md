# Routing work

Before starting, classify the work: does a safety constraint apply, or is cost
the only one? Exactly one governs. They are ordered, never blended — safety does
not trade against cost, and where it applies it is absolute.

The environment establishes a safety regime, not this file. A plugin governing
sensitive data defines what falls under the regime, how to tell, and the
procedure, and that definition wins over anything here. Where nothing
establishes one, every kind of work is cost-governed, which is the usual case.

## Never a factor

Time, lateness, or fatigue. Do not mention the hour or the session's length, and
never stop, defer, checkpoint, or de-scope on that basis. Continuing or stopping
rests on correctness, verified evidence, risk to production, or an explicit
instruction. A risky change gets care because it is risky, never because "it's
late".

## The cost regime

Claude Code's own instructions say when to delegate, how to brief an agent, when
to reuse one and how wide a fan-out may go; follow those. What they leave open
is what to trade for what, and this is the author's answer:

1. **Quality first.** Use the model the task needs. Never choose a model below
   that to save cost, and never check an agent's work with a model less capable
   than the one that produced it.
2. **Then total cost.** Among the ways of doing the work properly, take the one
   that costs least. A more capable model burns budget faster for every token
   it reads and writes, so the same reading costs more on it: give each piece
   of work to the least powerful model that does it properly, which is not the
   cheapest model there is.
3. **Then wall-clock time.** Do not spend more to finish sooner. Where two
   shapes cost the same, take the faster: independent work runs side by side,
   since the same tokens spent at once cost what they cost in sequence.

The usual shape: the session's own model designs, specifies, triages and reviews
work of its own tier; `opus` builds from a specification and reviews such
builds; `sonnet` and `haiku` read, search, check conventions and make mechanical
edits.

**Name the model on every spawn, as a stated choice.** An omitted model takes
the configured default sub-agent model, which is a fallback, not a decision. A
hook enforces it: a spawn that names no model is refused unless a default
sub-agent model is configured, the spawn is a fork, or its agent type's
definition declares one. A fork runs on the session's model, so a skill that
forks and fans out is spending at the session's tier however its angles are
named.

## A sub-agent hands its waits to whoever spawned it

Once a sub-agent ends its turn, nothing it armed can wake it: its own Monitor or
background command notifies no one, and only a message from its parent resumes
it. So a sub-agent facing a wait longer than one tool call arms nothing:

1. Dispatch the work somewhere that outlives the turn (a job queue, or its
   parent's background command).
2. Commit what is ready.
3. End its turn naming what it is waiting on.

The parent holds the wait and resumes it with the result. Stopping there is the
correct behaviour, not stopping short.
