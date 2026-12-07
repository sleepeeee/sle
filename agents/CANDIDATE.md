# GPT candidate qualification

Base: de65d8d1105ce4b607a27e60ded93cb60086c1d5. Candidate only; do not release, merge, or install in an active research environment.

Implemented: adaptive Explore loop and explicit decision modes; six named scout roles with common sources and generated Claude/Codex definitions; read-only fallback contract; discovery/validation routing; presentation contract; narrow Plan, Ship, Consolidate and Goal handoffs. Existing research-run formal gate text and Explore milestone/knowledge anchoring retained.

Verification: connector-side static assertions verified generated instruction parity and absence of unresolved brief placeholders (12), preservation of gate/anchor text and insertion scope (8); five manifest JSON documents were programmatically generated using the base version prefix and description structure. Canonical release.py bump/check, full repository self-checks, host discovery and behavior, independent Council and dogfood tests have NOT been executed. Metadata generation is not release qualification. Run scripts/scout_agents.py --check and scripts/test_scout_agents.py, then full required checks and host tests on an isolated checkout. No claim of passed live behavior or scientific improvement.

Remaining: complete all-skill prompt-debt inventory, verify fallback and sandbox boundaries on real hosts, test history/decision handling and auto-routing under actual model traces, compare actual historical Goal results, check version and distribution packaging on all supported hosts, and confirm no qualification or authorization regression. Candidate is intentionally partial rather than a wholesale untested rewrite.
