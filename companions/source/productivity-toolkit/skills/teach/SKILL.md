---
name: teach
description: "On explicit request, start or continue a long-term, sourced teaching program with formative checks, practice, and trackable progress."
---

# Teach — sustained learning project, ChatGPT-web adapter

Use when user explicitly chooses an ongoing learning track or requests `teach`. A one-off explanation is **not** a teaching project. Original skill is stateful and folder-based; this adaptation must distinguish **conversation state** from **durable saved state**.

## Entry and mission

1. Find the learning mission: why the user is learning, practical goal, time/effort constraints, baseline abilities and preferences. If known already, do not re-ask. If unknown, ask only necessary decision questions; a short baseline exercise can calibrate without making assumptions.
2. State an observable goal and completion/exit criteria, not a vague hope. Let the learner revise the mission; confirm material changes rather than silently replacing it.
3. Prefer authoritative primary sources and current references. Gather credible sources before teaching material that requires external verification; keep a link and a credibility note for each. Don't teach guessed procedural steps or claim the model's unaudited memory is evidence.

## Learning workspace (logical, not imaginary)

Use the following conceptual artifacts, following the reference formats bundled with this skill:
- `MISSION.md` — reason to learn, baseline, scope, measurable outcomes, and preferences.
- `RESOURCES.md` — vetted primary sources plus practitioner communities, clearly distinguished.
- `lessons/NNNN-slug.html` — short, focused lessons if **actual** file authoring is available; otherwise accessible in-chat lesson text with source links.
- `reference/*.html` — compact, reusable cheat sheets; in-chat equivalents if no file export.
- `learning-records/NNNN-slug.md` — observable achievements, mistakes, uncertainties, and future reviews.
- `NOTES.md` — learner preferences and corrections.
- `assets/*` — reusable stylesheet/components only when producing real files.

**Persistence gate:** Before saying a workspace/record exists, check that an authorized durable storage tool (for example accessible Drive or file library) is actually connected and a save succeeded. When not available or not authorized, maintain a structured lesson + record **in the conversation** and offer portable exports; mark it **not persisted**. Do not guarantee continuity in a new conversation without an actual saved record or user-provided handoff. Never assume CLI access or a repo.

## Loop for each lesson

1. Read the mission and prior **actually accessible** records. Identify the next step within the learner's zone of proximal development; if there are no records, do an honest short initial assessment rather than pretending the level is known.
2. Choose **one tangible win** for the current session, tied to the mission. Teach minimal necessary knowledge from sources, then demonstrate.
3. Practice actively with immediate feedback, then test recall independently. Balance correct-option positions in multiple choice, or use open recall; don't give away the answer. Do not treat familiarity as durable mastery.
4. Update a learning record with what the learner *demonstrated*, what they missed, and confidence. Record unknown words/concepts precisely; do not infer competence from politeness or passive reading.
5. Plan relevant retrieval practice, spacing and interleaving. **Do not claim scheduled reminders are active** unless an actual scheduling action succeeds. Regularly reconsider whether new lessons, review, drills or practical application are the best next step.
6. Finish when the mission's observable success criteria are met, or when the learner chooses to stop. A user may ask to pause without losing the current conversation.

## Lesson shape

- Topic, mission-linked outcome, prerequisites, source links.
- Clear explanation with defined terms and one worked example.
- One short exercise and one independent retrieval check.
- Corrections with rationale and reference material.
- Evidence-based progress record and next appropriate review/lesson.

## Output and limitations

Original `teach` produces self-contained HTML lessons with a shared stylesheet. Do so only when file generation is possible and useful; otherwise use native ChatGPT content and do not pretend HTML files are on disk. Share sources and caveats. Adapt the lesson's language and accessibility to the learner; don't copy the original command's assumption that every learner has a working directory.

Bundled references: [MISSION-FORMAT](references/MISSION-FORMAT.md), [RESOURCES-FORMAT](references/RESOURCES-FORMAT.md), [LEARNING-RECORD-FORMAT](references/LEARNING-RECORD-FORMAT.md), [GLOSSARY-FORMAT](references/GLOSSARY-FORMAT.md).

Based on Matt Pocock's `teach` (MIT), with extra web/persistence safeguards; see `ATTRIBUTION.md`.
