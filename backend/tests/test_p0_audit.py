from app.agent_graph import rule_issues
from app.config import Settings, validate_runtime_settings
from app.evidence import sanitize_facts
import pytest


def test_semantic_evidence_rejects_fabricated_claim():
    segs={1:{"id":1,"text":"确认周五上线检查"}}
    kept,rejected=sanitize_facts([{"text":"决定收购竞争对手公司","segment_ids":[1]}],{1},segs)
    assert not kept and rejected


def test_partial_invalid_citation_taints_claim():
    segs={1:{"id":1,"text":"确认上线"}}
    kept,_=sanitize_facts([{"text":"确认上线","segment_ids":[1,999]}],{1},segs)
    assert not kept


def test_summary_and_due_evidence_gate():
    minutes={"summary":"摘要","topics":[{"title":"t","summary":"s","evidence_segment_ids":[1]}],
      "decisions":[],"open_questions":[],"risks":[],"facts":[],
      "action_items":[{"text":"周岚负责检查","owner":"周岚","due":"2027-01-01","evidence_segment_ids":[1]}]}
    issues=rule_issues(minutes,{1},[{"id":1,"text":"周岚负责检查","speaker_name":"周岚"}])
    assert any(i["field"]=="summary" and i["severity"]=="high" for i in issues)
    assert any("截止" in i["message"] and i["severity"]=="high" for i in issues)


def test_unknown_env_fail_closed(monkeypatch):
    monkeypatch.setenv("MINUTESTRACE_TYPO_DEMO","true")
    with pytest.raises(RuntimeError):
        validate_runtime_settings(Settings())
