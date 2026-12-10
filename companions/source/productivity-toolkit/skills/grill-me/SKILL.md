---
name: grill-me
description: "Run a user-requested standalone interview to sharpen a loose idea without requiring a repository; preserve formal interview history in the user-authorized single document."
---

# Grill me — standalone entry point

The user explicitly asked to sharpen a loosely formed idea, product direction, writing project, or other decision. This is **conversation-only** and works without a repository, except for the user-authorized [GPT interview history](../grilling/references/history-policy.md). The recording exception does not permit implementation.

Follow the complete `grilling` procedure from this plugin (sibling skill `grilling`). In environments that cannot explicitly call other skills, use this embedded fallback: establish goal/scope; map a design tree; ask rounds consisting only of independent, currently answerable decisions; give one recommended answer per question; await the user's answers; recompute the next frontier; verify facts yourself when tools allow; summarize decisions and open uncertainties; **stop for shared-understanding confirmation before taking action**. For continuity, the fallback also inherits Grilling's existing-decision/source checks, zero redundant questions, scope/authority checks and confirmed decision-delta handoff; the fallback must also read and apply the GPT interview history rule before the interview, after answered rounds, and at shared-understanding confirmation. If core grilling is active, it alone writes; fallback writes only if acting as the interviewer. No other files are written. For a project that keeps a decision index and a project-specific research charter, read `.rsx/notes/DECISIONS.md` and relevant UD originals from the same verified snapshot as the applicable Charter; filter by research line, follow supersession, check scope and authority, and do not treat AI proxy or expired approvals as user decisions. If unavailable, use targeted history and disclose the gap. Hand off confirmed changes with source/date, scope, status and supersession, never claim they are persisted.

Do not create other files or enter implementation mode by default. Favor a fresh conversation when old plans would bias the interview, unless the user explicitly wants continuity. If a choice can only be settled by trying a prototype or seeing an example, flag it rather than asking repeatedly.

The original `grill-me` uses the `grilling` skill as its core. This adapter includes a reliable fallback so invocation does not break on hosts without skill-to-skill loading. Source: Matt Pocock, MIT; see `ATTRIBUTION.md`.

## Research context routing

For scientific mechanism, causal inference, unknown phenomena, or a research continuation with an unresolved scientific explanation, read [the shared Scientific Hypothesis Lifecycle contract](../grilling/references/scientific-hypothesis-lifecycle-v1.md) before starting the interview; apply its research-specific branch in `grilling` even in fallback mode. For simple replication, implementation, measurements, or unrelated decisions, invoke the research branch only when useful; do not force hypotheses. Keep the explicit invocation and shared-understanding gate; this is conversation-only.
