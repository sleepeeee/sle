---
name: to-questionnaire
description: "On explicit request, make a concise discovery questionnaire for one other person who holds facts or decisions the user needs."
---

# To-questionnaire — get missing answers from an external knowledge holder

Only run when user requests a questionnaire for somebody who possesses missing domain knowledge. Distinguish from `grill-me` (answers are the user's decisions) or research (the answers are in available sources).

## Interview the send, not the subject

Ask at most the two missing details in sequence, unless already provided:
1. **Who receives it?** Role, familiarity with the topic, relationship to the user. This sets tone and necessary context.
2. **What must they provide?** Concrete facts/decisions they own, and what the user must be able to decide afterward.

Do **not** interrogate the user about facts that are unknown precisely because the recipient holds them. If the conversation already contains these answers, draft immediately.

## Document

Create a ready-to-send Markdown questionnaire in the current conversation; save an actual `.md` file only if a file-writing tool is available and the save succeeds. Do not claim to have sent it.

Use this structure:

# [Discovery questionnaire title]

**Purpose:** decision this unlocks.
**From / To:** roles, if known.
**How answers will be used:** concrete follow-up.

## Context
[One short paragraph for a recipient new to the discussion.]

## How to answer
[Deadline only if user provided one; allow partial answers, uncertainty and “I don't know”.]

## [Most important theme]

### [One clear question, one idea]
> [Answer space]

[Optional one-line reason if ambiguous.]

## Anything else?
[What did we fail to ask that matters?]

Prioritize highest-impact questions; group by theme; no compounded or falsely conditional questions. Cover every item the user named as a desired answer. If several people own different facts, produce one questionnaire per recipient only when the user requests that.

Source: Matt Pocock, `to-questionnaire` (MIT); see `ATTRIBUTION.md`.
