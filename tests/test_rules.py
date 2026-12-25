from app.kube import clean_template, compare
from app.models import Snapshot
from app.rules import decide

GOOD = {"metadata": {}, "spec": {"containers": []}}


def snap(**given) -> Snapshot:
    s = Snapshot(**{"service": "payment", "trigger": "not-ready", "orders_ok": True, "replicas": 1, "generation": 2, **given})
    for source in ("orders", "deployment", "rollout", "kube-triage", "memory", "errors"):
        s.add(source, "fact")
    return s


CHANGED = {"changes": ["image: a -> b"], "changed_minutes_ago": 2, "good_template": GOOD}


def fix(s: Snapshot) -> str | None:
    proposal, reason = decide(s)
    assert proposal or reason
    return proposal.fix if proposal else None


def test_each_known_fault_gets_its_fix():
    assert fix(snap(findings=["image-pull"], **CHANGED)) == "rollback"
    assert fix(snap(findings=["missing-config"], **CHANGED)) == "rollback"
    assert fix(snap(findings=["oom-killed", "crash-loop"], memory_limit_lowered=True, **CHANGED)) == "rollback"
    assert fix(snap(trigger="memory-forecast")) == "restart"
    assert fix(snap(trigger="scaled-to-zero", replicas=0)) == "scale_up"
    assert fix(snap(trigger="orders-failing", orders_ok=False, errors=5, **CHANGED)) == "rollback"


def test_no_fix_when_the_facts_are_not_enough():
    assert fix(snap(trigger="orders-failing", orders_ok=False, errors=5)) is None
    assert fix(snap(findings=["image-pull"])) is None
    assert fix(snap(findings=["oom-killed"], **CHANGED)) is None, "a new release may leak"
    assert fix(snap(orders_ok=False, errors=5, **{**CHANGED, "changed_minutes_ago": 300})) is None, "old change"
    assert fix(snap()) is None


def test_every_proposal_cites_evidence():
    proposal, _ = decide(snap(findings=["image-pull"], **CHANGED))
    assert proposal.evidence == ["E3", "E4"]


def template(**container) -> dict:
    base = {"name": "app", "image": "a:1", "env": [{"name": "ADDR", "value": "x:1"}],
            "resources": {"limits": {"memory": "20Mi"}}}
    return {"metadata": {"labels": {"pod-template-hash": "h", "app": "a"}}, "spec": {"containers": [{**base, **container}]}}


def test_compare_names_the_change():
    assert compare(template(), template()) == ([], False)
    assert compare(template(), template(image="a:2")) == (["image: a:1 -> a:2"], False)
    assert compare(template(), template(resources={"limits": {"memory": "8Mi"}})) == (["memory limit: 20Mi -> 8Mi"], True)
    assert compare(template(), template(resources={"limits": {"memory": "1Gi"}}))[1] is False
    assert compare(template(), template(env=[{"name": "ADDR", "value": "x:2"}]))[0] == ["env ADDR: x:1 -> x:2"]


def test_compare_hides_secrets():
    old, new = (template(env=[{"name": "DB_PASSWORD", "value": v}]) for v in ("one", "two"))
    assert compare(old, new)[0] == ["env DB_PASSWORD: hidden -> hidden"]


def test_clean_template_drops_only_the_generated_label():
    assert clean_template(template())["metadata"]["labels"] == {"app": "a"}
