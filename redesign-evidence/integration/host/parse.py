import json,sys
t=open(sys.argv[1],encoding="utf-8").read();d=json.loads(t[t.index("{"):])
print(d.get("result","")[:int(sys.argv[2]) if len(sys.argv)>2 else 2500])
print("---stats: cost",d.get("total_cost_usd"),"turns",d.get("num_turns"),"subagents",json.dumps(d.get("subagent_stats",{}).get("by_type")),"spawned",d.get("subagent_stats",{}).get("spawned"))
