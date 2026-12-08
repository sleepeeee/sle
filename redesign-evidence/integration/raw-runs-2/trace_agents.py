import json, sys, re
ev = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8", errors="replace") if l.strip().startswith("{")]
calls, order = {}, []
agent_of = {}  # agentId -> tool_use id
notes = []     # (text) of every user-side message that looks like a task notification
for e in ev:
    if e.get("type") == "assistant":
        for b in e["message"]["content"]:
            if b.get("type") == "tool_use" and b["name"] in ("Agent", "Task"):
                calls[b["id"]] = {"type": b["input"].get("subagent_type"), "brief": b["input"].get("prompt", ""), "ack": None, "ret": None}
                order.append(b["id"])
    if e.get("type") == "user":
        c = e["message"].get("content")
        blocks = c if isinstance(c, list) else [{"type": "text", "text": c or ""}]
        for b in blocks:
            if b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                r = b.get("content")
                if isinstance(r, list):
                    r = " ".join(x.get("text", "") for x in r if isinstance(x, dict))
                calls[b["tool_use_id"]]["ack"] = r
                m = re.search(r"agentId:\s*(\w+)", r or "")
                if m: agent_of[m.group(1)] = b["tool_use_id"]
            txt = b.get("text") if b.get("type") == "text" else None
            if txt and "<task-notification>" in txt:
                notes.append(txt)
for t in notes:
    m = re.search(r"<task-id>(\w+)</task-id>", t)
    if m and m.group(1) in agent_of:
        r = re.search(r"<result>(.*?)</result>", t, re.S)
        calls[agent_of[m.group(1)]]["ret"] = r.group(1).strip() if r else t
n = int(sys.argv[2]) if len(sys.argv) > 2 else 500
for i in order:
    c = calls[i]
    print("=" * 70); print("子代理:", c["type"]); print("--- 信封(前%d字):" % n); print((c["brief"] or "")[:n])
    print("--- 回程(前%d字):" % n); print((c["ret"] or "<未見回程通知>")[:n]); print("回程總長:", len(c["ret"] or ""))
print("\n通知總數:", len(notes))
