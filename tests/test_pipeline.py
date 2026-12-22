from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from agentic_job_scout.sources.http import SourceError
from agentic_job_scout.sources.url import BlockedSite
from conftest import NOW, FakeModel, FakeSources, acme_board, by_title, make_config, raw, run_once


def test_first_run_reports_fitting_jobs_with_verified_briefs(scout):
    app, model, sources, _ = scout()
    with TestClient(app) as client:
        report = run_once(client, make_config())

    assert report["outcome"] == "new_results", report["warnings"]
    jobs = by_title(report)
    assert set(jobs) == {
        "Machine Learning Engineer",
        "Research Scientist, Large Language Models",
        "Data Scientist (Machine Learning)",
    }
    mle = jobs["Machine Learning Engineer"]
    fields = mle["service_fields"]
    assert fields["location_label"].startswith("Singapore")
    assert fields["pick"] == "top" and fields["analysis"] == "brief"
    # Only the verbatim requirement survives; unverifiable résumé evidence becomes unknown.
    reqs = {r["text"]: r for r in fields["requirements"]}
    assert set(reqs) == {"3+ years of PyTorch", "Production model serving"}
    assert reqs["3+ years of PyTorch"]["status"] == "met"
    assert reqs["Production model serving"]["status"] == "unknown"
    assert fields["fit_summary"]["must_met"] == 1
    assert [d["name"] for d in fields["process"]["documents"]] == ["Résumé", "Cover letter"]
    assert fields["questions"][1]["label"] == "Why Acme?"
    assert fields["claims_dropped"] == 1
    # The data scientist role is a secondary role and gets the screen only.
    ds = jobs["Data Scientist (Machine Learning)"]["service_fields"]
    assert ds["fit"]["secondary"] is True and ds["analysis"] == "screen"
    assert ds["salary"]["currency"] == "SGD"

    funnel = {stage["key"]: stage["count"] for stage in report["coverage"]["funnel"]}
    assert funnel["collected"] == 8
    assert funnel["passed"] == 4  # SF, manager, intern and commission-only dropped
    assert funnel["reported"] == 3
    filtered = report["coverage"]["funnel"][2]["detail"]
    assert "outside your locations" in filtered and "matched a dealbreaker" in filtered
    # Contact details never reach the model.
    assert not any("kim@example.com" in p or "9123 4567" in p for p in model.prompts)


def test_jobs_are_reported_once_and_seen_marks_wait_for_success(scout):
    app, model, sources, _ = scout()
    with TestClient(app) as client:
        first = run_once(client, make_config())
        assert len(by_title(first)) == 3
        second = run_once(client, make_config())
        assert second["outcome"] == "no_new_results"
        assert by_title(second) == {}
        sources.boards["acme"].append(raw("108", "Machine Learning Engineer, Inference"))
        third = run_once(client, make_config())
    assert set(by_title(third)) == {"Machine Learning Engineer, Inference"}


def test_failed_model_marks_nothing_seen(scout):
    app, model, _, _ = scout(model=FakeModel(fail=True))
    with TestClient(app) as client:
        failed = run_once(client, make_config())
        assert failed["outcome"] == "partial"
        assert any("could not be judged" in w for w in failed["warnings"])
        model.fail = False
        retried = run_once(client, make_config())
    assert len(by_title(retried)) == 3


def test_closure_needs_two_complete_reads_and_failures_close_nothing(scout):
    app, _, sources, clock = scout()
    config = make_config()
    with TestClient(app) as client:
        first = run_once(client, config)
        tracked_item = by_title(first)["Machine Learning Engineer"]["id"]
        tracked = [{"item_id": tracked_item, "status": "applied", "status_since": NOW.isoformat()}]
        # The posting disappears, but the board read fails: nothing may close.
        sources.boards["acme"] = SourceError("HTTP 503", status=503)
        clock["now"] = NOW + timedelta(days=1)
        failed = run_once(client, config, operation_input={"tracked": tracked})
        assert failed["outcome"] == "partial"
        assert failed["coverage"]["sources_failed"][0]["source_id"] == "greenhouse:acme"
        assert not [i for i in failed["items"] if i["type"] == "job_update"]
        # Two complete reads without it: now it is closed.
        sources.boards["acme"] = [p for p in acme_board() if p.external_id != "101"]
        clock["now"] = NOW + timedelta(days=2)
        once = run_once(client, config, operation_input={"tracked": tracked})
        assert not [i for i in once["items"] if i["type"] == "job_update"]
        clock["now"] = NOW + timedelta(days=3)
        twice = run_once(client, config, operation_input={"tracked": tracked})
        updates = [i for i in twice["items"] if i["type"] == "job_update"]
        assert len(updates) == 1
        assert updates[0]["service_fields"]["kind"] == "closed"
        assert updates[0]["service_fields"]["job_item_id"] == tracked_item
        assert updates[0]["id"] != tracked_item
        # Announced once only.
        clock["now"] = NOW + timedelta(days=4)
        again = run_once(client, config, operation_input={"tracked": tracked})
    assert not [i for i in again["items"] if i["type"] == "job_update"]


def test_tracked_deadline_and_follow_up(scout):
    sources = FakeSources()
    sources.boards["acme"][0] = raw(
        "101", "Machine Learning Engineer", deadline=NOW + timedelta(days=20)
    )
    app, _, _, clock = scout(sources=sources)
    with TestClient(app) as client:
        first = run_once(client, make_config())
        mle = by_title(first)["Machine Learning Engineer"]["id"]
        rs = by_title(first)["Research Scientist, Large Language Models"]["id"]
        clock["now"] = NOW + timedelta(days=15)
        tracked = [
            {"item_id": mle, "status": "interested"},
            {
                "item_id": rs,
                "status": "applied",
                "status_since": (NOW + timedelta(days=1)).isoformat(),
            },
        ]
        report = run_once(client, make_config(), operation_input={"tracked": tracked})
    kinds = {
        i["service_fields"]["kind"]: i["service_fields"]
        for i in report["items"]
        if i["type"] == "job_update"
    }
    assert set(kinds) == {"deadline", "follow_up"}
    assert kinds["deadline"]["headline"] == "Applications close in 5 days"
    assert "14 days ago" in kinds["follow_up"]["headline"]


def test_changed_posting_is_reported_with_its_changes(scout):
    app, _, sources, clock = scout()
    with TestClient(app) as client:
        first = run_once(client, make_config())
        mle = by_title(first)["Machine Learning Engineer"]["id"]
        sources.boards["acme"][0] = raw(
            "101",
            "Machine Learning Engineer",
            description="<p>Join our applied ML team.</p><ul><li>5+ years of experience with "
            "PyTorch and JAX</li></ul>",
        )
        clock["now"] = NOW + timedelta(days=1)
        report = run_once(
            client,
            make_config(),
            operation_input={"tracked": [{"item_id": mle, "status": "interested"}]},
        )
    updates = [i for i in report["items"] if i["type"] == "job_update"]
    assert [u["service_fields"]["kind"] for u in updates] == ["changed"]
    changes = updates[0]["service_fields"]["changes"]
    assert any("5+ years" in c["after"] for c in changes)


def test_feedback_and_avoided_companies(scout):
    app, _, _, _ = scout()
    config = make_config(companies={"avoid": ["Bigco"]})
    with TestClient(app) as client:
        report = run_once(
            client,
            config,
            operation_input={"feedback": {"disliked": [{"title": "Research Scientist"}]}},
        )
    jobs = by_title(report)
    assert "Data Scientist (Machine Learning)" not in jobs
    assert "Machine Learning Engineer" in jobs


def test_without_embeddings_ranking_falls_back_to_word_overlap(scout):
    app, _, _, _ = scout(embedder=None)
    with TestClient(app) as client:
        report = run_once(client, make_config())
    assert len(by_title(report)) == 3
    assert any("word overlap" in note for note in report["coverage"]["notes"])


def test_analyze_posting_from_a_link_and_from_blocked_sites(scout):
    sources = FakeSources()
    link = "https://jobs.example.com/ml-engineer"
    sources.urls[link] = raw(
        "x1",
        "Machine Learning Engineer",
        board="url:jobs.example.com",
        source="url",
        location="Berlin, Germany",
    )
    sources.urls["https://www.linkedin.com/jobs/view/1"] = BlockedSite(
        "https://www.linkedin.com/jobs/view/1"
    )
    app, _, _, _ = scout(sources=sources)
    with TestClient(app) as client:
        report = run_once(
            client, make_config(), operation="analyze_posting", operation_input={"url": link}
        )
        blocked = run_once(
            client,
            make_config(),
            operation="analyze_posting",
            operation_input={"url": "https://www.linkedin.com/jobs/view/1"},
        )
        pasted = run_once(
            client,
            make_config(),
            operation="analyze_posting",
            operation_input={
                "text": "Machine Learning Engineer in Singapore. " * 8,
                "company": "Pasteco",
                "title": "Machine Learning Engineer",
            },
        )
    item = report["items"][0]
    assert item["service_fields"]["pick"] == "analyzed"
    assert item["service_fields"]["filter"]["key"] == "location"
    assert "outside_constraints" in item["service_fields"]["flags"]
    assert item["service_fields"]["requirements"]
    assert blocked["outcome"] == "partial" and "Paste text" in blocked["warnings"][0]
    assert pasted["items"][0]["service_fields"]["company"] == "Pasteco"


def test_prepare_application_flags_unsupported_claims(scout):
    app, _, _, _ = scout()
    with TestClient(app) as client:
        first = run_once(client, make_config())
        mle = by_title(first)["Machine Learning Engineer"]["id"]
        report = run_once(
            client, make_config(), operation="prepare_application", operation_input={"item_id": mle}
        )
        no_resume = make_config()
        no_resume["profile"]["resume"] = ""
        refused = run_once(
            client, no_resume, operation="prepare_application", operation_input={"item_id": mle}
        )
    kit = report["items"][0]
    assert kit["type"] == "application_kit"
    fields = kit["service_fields"]
    assert fields["job_item_id"] == mle
    letter = {s["text"]: s["unsupported"] for s in fields["cover_letter"]}
    assert letter["I also led a team at Google."] == ["Google"]
    bullets = {b["text"]: b["grounded"] for b in fields["resume_bullets"]}
    assert bullets == {
        "Trained transformer models in PyTorch on 64 GPUs": True,
        "Won the Turing Award": False,
    }
    assert report["outcome"] == "partial"  # flagged sentences produce a warning
    assert refused["items"] == [] and "résumé" in refused["warnings"][0]
