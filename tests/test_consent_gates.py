"""授權閘門回歸（公開化第三批審查的 findings）：舊政策升級、全域拒絕不被專案推翻、計畫與派發同一條件、帳本席數不放寬。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_goal_ledger as L  # noqa: E402
import sle_policy  # noqa: E402


@pytest.fixture
def world(tmp_path, monkeypatch):
    g = tmp_path / "global.json"
    monkeypatch.setenv("SLE_POLICY_GLOBAL", str(g))
    monkeypatch.delenv("SLE_POLICY_SET", raising=False)
    proj = tmp_path / "proj"
    (proj / ".rsx").mkdir(parents=True)
    return g, proj


def test_legacy_confirmed_true_still_loads_and_web_stays_off(world):
    g, proj = world
    g.write_text(json.dumps({"setup": {"confirmed": True}}), encoding="utf-8")
    pol = sle_policy.resolve(str(proj))["policy"]
    assert pol["consent"]["web_transfer"] == "unasked"
    plan = sle_policy.dispatch_plan(pol, "ship", "claude")
    assert "chatgpt" not in plan["web"] and "gemini_web" not in plan["web"]


def test_global_deny_cannot_be_flipped_by_project(world):
    g, proj = world
    g.write_text(json.dumps({"consent": {"web_transfer": "deny"}}), encoding="utf-8")
    (proj / ".rsx" / "policy.json").write_text(json.dumps({"consent": {"web_transfer": "allow"}}), encoding="utf-8")
    assert sle_policy.resolve(str(proj))["policy"]["consent"]["web_transfer"] == "deny"
    assert sle_policy.resolve(str(proj), sets=['consent.web_transfer="allow"'])["policy"]["consent"]["web_transfer"] == "allow"


def test_ledger_seats_never_loosen():
    assert L._led_seats([{"event": "start"}]) == 2
    assert L._led_seats([{"event": "start", "required_seats": 3}]) == 3
    assert all(L._led_seats([{"event": "start", "required_seats": v}]) == 2 for v in (0, 4, True, "1", None))
