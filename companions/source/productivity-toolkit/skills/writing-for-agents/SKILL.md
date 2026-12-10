---
name: writing-for-agents
description: "Write or review instructions that another AI agent reads, including skills, AGENTS.md, CLAUDE.md, specs, and reusable prompts."
---

# Writing for agents — improve agent-facing instructions

An agent is the **reader**, not necessarily the author. Apply this reference when drafting or reviewing skills, `AGENTS.md`, `CLAUDE.md`, spec, tickets, tool instructions, prompts, runbooks, or docs directed at another agent.

## Two loads

- **Context load:** always-loaded text costs tokens and attention every turn. Describe triggers precisely; move conditional details out of the always-loaded pointer.
- **Cognitive load:** the burden on humans to know what documents exist and when to use them. Do not hide human decisions behind automation.

## Review and editing procedure

1. Identify the reader agent, invocation context, intended change to behavior and observable completion criteria. Establish the original user's goal, constraints and work scope; do not quietly substitute a different one.
2. Distinguish **steps** (ordered actions) from **reference** (rules/definitions). Organize a hierarchy: in-file steps -> nearby supporting reference -> separate on-demand linked reference. Keep related definitions and caveats together.
3. Write **context pointers** with a strong leading word, a precise when-to-use condition, and one entry for every truly distinct branch. Do not spend tokens repeating synonyms for the same branch.
4. Give each step checkable completion criteria: both *clarity* (what counts as done) and *demand* (exhaustiveness required). Avoid vague “complete the work” and premature completion caused by visible next steps.
5. **Prune no-ops, duplicate rules, sediment and sprawl.** Delete a sentence only if removing it does not change the agent's observable behavior; do not blindly shorten away safeguards or capabilities.
6. Separate model-known generic explanation from task-specific rules. Prefer executable tests or examples that reveal real failure modes. Preserve essential constraints, error handling, verification and user approval gates.
7. Review whether the prompt is overfitted to one repo, model, or recent conversation. Generalize the task class while keeping exact project constraints and the required evidence. Verify the document in at least one realistic test if execution is possible; otherwise mark it untested.

## Splitting rules

Split by **invocation** when different tasks need different rule sets. Split by **sequence** when showing future steps tempts the agent to rush a hard current step. Put branch-specific reference behind a pointer and load it only when needed. Don't split a short, clear workflow merely for modularity.

## Skills mechanics

When writing an actual portable skill/plugin, consult [SKILL-MECHANICS](references/SKILL-MECHANICS.md) and applicable host schema rather than copying Claude-specific syntax blindly. A prompt or skill document is not an MCP server, and a skill alone does not grant file-system, memory, browser, or automation access.

## Output

Provide the revised artifact and a brief explanation of meaningful behavioral changes, not a generic verbosity score. When it is an existing document, preserve contract and scope unless the user explicitly asks to redesign. Where requirements conflict, explain the trade-off instead of silently overriding one. Do not start implementing the requested downstream work unless asked.

Based on Matt Pocock's `writing-for-agents` (formerly `writing-great-skills`), MIT; see `ATTRIBUTION.md`.
