"""A report as Markdown, for the download link."""

from __future__ import annotations

from typing import Any

from agentic_sdk.contracts import ReportEnvelope

STATUS_MARKS = {"met": "✓", "partial": "~", "gap": "✗", "unknown": "?"}


def salary_text(salary: dict[str, Any] | None) -> str | None:
    if not salary:
        return None
    if salary.get("text"):
        return str(salary["text"])
    low, high = salary.get("minimum"), salary.get("maximum")
    if low is None and high is None:
        return None
    money = "–".join(f"{v:,.0f}" for v in (low, high) if v is not None)
    period = {"year": "/yr", "month": "/mo", "hour": "/h"}.get(salary.get("period") or "", "")
    return f"{salary.get('currency') or ''} {money}{period}".strip()


def report_markdown(report: ReportEnvelope) -> str:
    lines = [f"# {report.title}", "", report.recap, ""]
    if report.warnings:
        lines += ["## Coverage warnings", "", *[f"- {warning}" for warning in report.warnings], ""]
    for item in report.items:
        f = item.service_fields
        if item.type == "job_update":
            lines += [f"## Update: {item.title}", "", f"**{f.get('headline')}** {f.get('detail')}"]
            lines += [
                f"- {c['field']}: {c.get('after') or c.get('before')}"
                for c in f.get("changes") or []
            ]
            lines += ["", f"<{item.source_url}>", ""]
            continue
        if item.type == "company_suggestion":
            lines += [f"## Company to watch: {item.title}", "", item.relevance, ""]
            continue
        if item.type == "application_kit":
            lines += [f"# {item.title}", "", "## Cover letter", ""]
            lines += [" ".join(s["text"] for s in f.get("cover_letter") or []), ""]
            lines += [
                "## Résumé bullets",
                "",
                *[f"- {b['text']}" for b in f.get("resume_bullets") or []],
                "",
            ]
            for answer in f.get("answers") or []:
                lines += [
                    f"### {answer['question']}",
                    "",
                    " ".join(s["text"] for s in answer["answer"]),
                    "",
                ]
            continue
        fit = f.get("fit") or {}
        lines += [f"## {f.get('role_title', item.title)} · {f.get('company', '')}", ""]
        facts = [f.get("location_label"), f.get("workplace"), salary_text(f.get("salary"))]
        lines += [" · ".join(str(x) for x in facts if x) + f" · fit {fit.get('score')}/10", ""]
        if f.get("tldr"):
            lines += [f"**TL;DR** {f['tldr']}", ""]
        lines += [f"**Why it fits:** {item.relevance}", ""]
        if f.get("requirements"):
            lines += ["### Requirements", ""]
            for req in f["requirements"]:
                mark = STATUS_MARKS.get(req.get("status"), "?")
                kind = "" if req.get("kind") == "must" else " (nice to have)"
                quote = f' — "{req["quote"]}"' if req.get("quote") else ""
                lines.append(f"- {mark} {req['text']}{kind}{quote}")
            lines.append("")
        process = f.get("process") or {}
        if process.get("documents") or process.get("steps"):
            lines += ["### How to apply", ""]
            lines += [f"- Submit: {d['name']}" for d in process.get("documents") or []]
            lines += [f"- Step: {s['text']}" for s in process.get("steps") or []]
            lines.append("")
        if f.get("watch_outs"):
            lines += ["### Watch out", "", *[f"- {w}" for w in f["watch_outs"]], ""]
        lines += [f"Apply: <{f.get('apply_url') or item.source_url}>", ""]
    return "\n".join(lines).rstrip() + "\n"
