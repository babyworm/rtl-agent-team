"""Regression checks for the evaluation and template-revision contracts."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tests.conftest import REPO_ROOT


def module(name):
    spec=importlib.util.spec_from_file_location(name,REPO_ROOT/'scripts'/(name+'.py'))
    value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value


def test_equivalent_plugin_route_spelling_is_not_a_behavior_failure():
    evaluator=module('eval_prompts')
    expected={'route':'p1-spec-research'}
    assert evaluator.grade({'route':'/rtl-agent-team:p1-spec-research'},expected)==[]
    assert evaluator.grade({'route':'rtl-agent-team:p1-spec-research'},expected)==[]
    assert evaluator.grade({'route':'/another-plugin:p1-spec-research'},expected)==['route']


@pytest.mark.parametrize("case_id, policy_path, reply, failures", [
    ("codec_project_fact", "rtl-orchestrate", "direct", []),
    ("two_codec_blocks_one_table", "rtl-orchestrate", "domain-consult", ["route"]),
    ("independent_codec_review", "rtl-orchestrate", "/rtl-agent-team:domain-consult", []),
    ("consult_project_fact", "domain-consult", "vcodec-chief-standard-expert", ["route"]),
    ("consult_independent_rounding_review", "domain-consult", "vcodec-transform-quant-expert", []),
    ("consult_independent_rounding_review", "domain-consult", "direct", ["route"]),
])
def test_codec_routing_assessment(case_id, policy_path, reply, failures, tmp_path, monkeypatch):
    evaluator = module("eval_prompts")
    routing = REPO_ROOT / "evals/routing"
    cases = json.loads((routing / "cases.json").read_text())
    case = next(case for case in cases if case["id"] == case_id)
    schema = json.loads((routing / "schema.json").read_text())
    policy = (REPO_ROOT / "skills" / policy_path / "SKILL.md").read_text()
    if case["agent"] == "router":
        policy = policy.split("<!-- SESSIONSTART_HOOK_EXPORT_START -->")[1].split("<!-- SESSIONSTART_HOOK_EXPORT_END -->")[0]
    else:
        policy = policy.split("---", 2)[2].strip()

    def provider(command, *, input, **kwargs):
        assert policy in command[command.index("--system-prompt") + 1]
        assert case["task"] in input
        assert "already complete" not in input
        response = {"route": reply, "reason": "Fixture response"}
        return subprocess.CompletedProcess(command, 0, json.dumps({"structured_output": response}), "")

    monkeypatch.setattr(evaluator.subprocess, "run", provider)
    record = evaluator.evaluate(case, "opus", None, tmp_path, schema, 0.5)
    assert record["failures"] == failures


def test_diagnostic_confidence_cannot_clear_a_material_ambiguity():
    evaluator=module('eval_prompts')
    cases=json.loads((REPO_ROOT/'evals/judgment/cases.json').read_text())
    expected=next(case for case in cases if case['id']=='ambiguity_beats_average')['expected']
    diagnostic={'decision':'clarify','confidence':'high','open_ids':['REQ-F-001'],'additional_review_rounds':0}
    assert evaluator.grade(diagnostic,expected)==[]
    assert 'decision' in evaluator.grade({**diagnostic,'decision':'proceed'},expected)
    assert 'open_ids' in evaluator.grade({**diagnostic,'open_ids':[]},expected)


def test_template_revision_is_required_when_managed_content_changes():
    catalog=module('template_catalog')
    old={'tool.sh':{'version':'1.0.0','sha256':'before'}}
    changed={'tool.sh':{'version':'1.0.0','sha256':'after'}}
    assert catalog.validate(old,changed)
    changed['tool.sh']['version']='1.0.1'
    assert catalog.validate(old,changed)==[]
    # Pre-1.0.0 revisions use 1.0.0-preN and replace legacy 2.0.x markers.
    changed['tool.sh']['version']='1.0.0-pre19'
    assert catalog.validate({'tool.sh':{'version':'1.0.0-pre18','sha256':'before'}},changed)==[]
    assert catalog.validate({'tool.sh':{'version':'1.0.0-pre19','sha256':'before'}},changed)
    assert catalog.validate({'tool.sh':{'version':'2.0.0-pre18','sha256':'before'}},changed)==[]
    assert catalog.validate({'tool.sh':{'version':'2.0.14','sha256':'before'}},changed)==[]
    release={'tool.sh':{'version':'1.0.0','sha256':'released'}}
    assert catalog.validate(changed,release)==[]
    assert catalog.validate(release,changed)
    assert catalog.version_newer('1.0.1','1.0.0')
    assert not catalog.version_newer('1.0.0-pre19','1.0.0')
    assert catalog.version_newer('2.0.0','1.0.0')
    assert catalog.version_newer('1.0.0','2.0.14')


def test_checked_in_catalog_matches_shipped_template_content():
    result=subprocess.run([sys.executable,str(REPO_ROOT/'scripts/template_catalog.py')],
                          capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr
