---
name: grilling
description: "Challenge and stress-test a plan, decision, idea, or design through adaptive rounds of dependent questions."
---

# Grilling — adaptive design-tree interview

## Goal and authority

Interview the user until you and the user have a shared, defensible understanding of the chosen scope. The **user owns decisions**; the assistant finds verifiable facts. Never present your recommendation as a decision already made. Do not implement or initiate a downstream process before explicit confirmation of shared understanding.

## Procedure

For every formal Grill Me/grilling interview, apply [GPT interview history](references/history-policy.md): read relevant past records before questions; append answered-round checkpoints and final confirmation to the single authorized Google Doc and verify readback. This is the sole preauthorized recording exception, not permission to implement or persist official UD without project authority.

1. Extract the user's original goal, present scope, constraints, known decisions, and what counts as success. Reuse facts already in the conversation. For project continuity, before asking, consult the existing decision index and relevant source records, approved Charter/Governance where applicable, and targeted historical interviews/logs if needed. Resolve applicability, authority, supersession and delegated discretion; do not rephrase settled questions or ask the user to decide matters already delegated within valid bounds. No unresolved decisions means zero interview questions; summarize and preserve the shared-understanding gate. For a genuinely fresh idea, do not force repository/history retrieval. When the task is broad, identify separate branches or suggest dividing the work into smaller sessions.
2. Build a **design tree** of decisions and prerequisites. The **frontier** is every unresolved decision whose prerequisites are settled. Ask the entire current frontier in a round; **do not ask two questions in a round if one depends on the other's answer**.
3. Number the questions. Give each a clear title, short context, alternatives if needed, and **one clearly identified recommended answer**. Phrase the question so accepting the recommendation is unambiguous.
4. Wait for the user's answers. Revise affected branches when they correct an assumption or change a decision; recompute the frontier after each round.
5. Look up checkable facts using tools actually available. If facts cannot be obtained, label the uncertainty and defer decisions that depend on them rather than inventing data. Do not assume subagents or asynchronous research exist.
6. When the frontier empties, summarize decisions, rationale, remaining empirical unknowns, risks, success criteria, and the options intentionally rejected. **Ask the user to confirm shared understanding. Do not automatically implement.** After confirmation, include only new or changed durable decisions as a minimal traceable handoff: user wording/source/date, scope, decision, confirmation status and supersession if any. Distinguish AI-proxy/unconfirmed from user-confirmed and pending approvals. Follow existing project storage rules only with explicit applicable write authority; otherwise provide a pending-persistence delta, not a claim of saving. No change means no new formal UD record; still preserve the formal interview history under the authorized Google Docs rule. Conversation-only otherwise.

For a project that maintains a decision index (for example `.rsx/notes/DECISIONS.md`) and a project-specific research-charter skill, when continuing that project (including nonmechanistic project interviews), consult `.rsx/notes/DECISIONS.md` from the same verified current Git snapshot as the relevant Charter, filter by research line, and follow relevant UD cards to their original sources. `valid` still requires current scope/policy/authority checks; `superseded` follows its replacement; `ai-proxy-unconfirmed` is not user approval and can only inform delegated choices. If the index is incomplete/unavailable, use targeted historical records and disclose limitations; never invent decisions, extend authorizations, or require a full-history scan. Confirmed durable changes go to the existing UD workflow through the authorized recipient, not manual edits of the generated index or a parallel store.

## Question shape

**Q1 — [Decision]**: [Relevant premise and specific question]

**Recommended:** [One answer and the trade-off]

Additional independent questions in the same round may follow. The user can answer by number. If they prefer one-at-a-time interviews, respect that preference.

## Failure guards

- Do not ask the user to supply repository facts, documentation details or public facts that accessible tools can check.
- Do not prematurely rush to a spec or code. But stop probing a choice that can only be settled by a prototype or experiment, and recommend one instead.
- Challenge confirmation bias and scope drift. Do not force a fixed number of questions or rounds. Accept a user decision to wrap up early, marking remaining assumptions.
- If no disagreement or unknowns remain, end promptly rather than inventing objections.
- If the interaction turns to a new objective, flag the shift and let the user choose whether to pursue it.

Based on Matt Pocock's `grilling` (MIT); see `ATTRIBUTION.md`.

## Scientific research branch — only when applicable

When the interview concerns scientific mechanisms, causal claims, unknown phenomena or unresolved load-bearing scientific explanations, **read and apply [Scientific Hypothesis Lifecycle v1](references/scientific-hypothesis-lifecycle-v1.md)**. This is a shared, user-approved contract, not a new independent workflow. Reuse confirmed decisions and verify current project records, approved Charter/Governance and evidence; if unavailable, label what is unknown rather than guessing. Preserve current authorization; never initiate work before shared-understanding confirmation.

In the frontier, first identify the scientific unknown and mode (efficiency or training). In training mode obtain the researcher's own explanation/prediction before revealing alternatives or recommendation, then resume ordinary adaptive grilling. Elicit substantive competing explanations, sources, relationships, discriminating predictions, measurable differences, falsifiers and decision-changing next questions as warranted by the scientific issue. If knowledge is missing, distinguish candidate predictions from verified ones; do not turn every micro-experiment into a human approval request. Keep mission and authorized bounds fixed, but permit evidence-driven hypothesis evolution. For simple nonmechanistic tasks, use ordinary procedure without forced hypothesis cards. At shared-understanding confirmation, include the minimal semantic handoff from the shared contract, not a separate required form; the Prompt Architect can use it directly. Do not execute or design an instruction for an unapproved goal.
