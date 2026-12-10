---
name: productivity-router
description: "Route explicitly requested productivity workflows to the right standalone skill, without automatically starting manual-only workflows."
---

# Productivity Toolkit — lightweight router

Use the seven specialist skills as separate workflows, not a mandatory pipeline. The user's **explicit request overrides routing heuristics**. Do not invoke unrelated skills, override the user's scope, or ask questions already answered in the current conversation.

## Routing table

| User wants | Skill | Invocation |
|---|---|---|
| Interview my vague idea / challenge all assumptions | `grill-me` | Only on explicit request |
| Stress-test a plan or decision now | `grilling` | May be automatic when unmistakable |
| Take verified current context to another agent or session | `handoff` | Only on explicit request |
| Start/continue ongoing learning over sessions | `teach` | Only on explicit request |
| Ask an external knowledge holder the right questions | `to-questionnaire` | Only on explicit request |
| Re-explain something they did not understand | `wait-what` | Only on explicit request |
| Draft/review AGENTS.md, CLAUDE.md, specs, prompts, agent-facing docs | `writing-for-agents` | Explicit or clear context |

Treat names and natural-language equivalents as valid explicit requests; literal slash commands are not required. Don't infer an instruction to create files or send messages from a request to discuss.

## Shared guardrails

- Anchor to the user's actual goal and current task; periodically check that a long interaction still serves it.
- Prefer confirmed context over assumptions. Ask only decisions the user must make, not facts that can be verified using available tools.
- Cite sources when research is needed; do not invent or overstate citations.
- Don't claim to open local repos, run shell commands, dispatch agents, access other chats, write files, send messages, or persist data if those capabilities are unavailable.
- When output must survive across sessions, write a **portable Markdown block** or create a durable file only through an actually available, authorized tool. State explicitly what was saved and where; otherwise mark as **not persisted**.
- A task can stop at any point. Never launch a follow-on skill or implement a plan without user consent when the skill requires a confirmation gate.
- If more than one skill seems useful, choose the narrowest one first; recommend switching later, but don't silently chain manual-only skills.

This is routing glue added in the ChatGPT adaptation, not an upstream productivity skill. See `ATTRIBUTION.md`.
