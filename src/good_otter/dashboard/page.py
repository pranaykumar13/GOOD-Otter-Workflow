"""Minimal control page. It has no control that marks a post published."""

from __future__ import annotations

from html import escape


def render_dashboard(payload: dict[str, object]) -> str:
    settings = payload["settings"]
    today = payload["today"]
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        "<title>GOOD Otter</title>",
        "<style>",
        "body{font-family:sans-serif;margin:2rem;line-height:1.4}",
        "section{margin:1.5rem 0}",
        "table{border-collapse:collapse} td,th{border:1px solid #ccc;padding:.3rem .6rem;text-align:left}",
        ".manual_action_required{background:#f6e2b8}",
        ".manual_link_unconfirmed{background:#d6e6f5}",
        "</style></head><body>",
        "<h1>GOOD Otter</h1>",
        f"<p>Next run {escape(str(payload['next_run_at']))} "
        f"({escape(str(settings['timezone']))}, {escape(str(settings['local_time']))}, "
        f"{escape(str(settings['frequency']))}).</p>",
        _controls(settings),
        _niches(payload["niches"]),
        _today(today),
        _history(payload["history"]),
        "</body></html>",
    ]
    return "\n".join(parts)


def _controls(settings: dict[str, object]) -> str:
    mode = str(settings["mode"])
    auto = "on" if mode == "autonomous" else "off"
    return "\n".join(
        [
            "<section><h2>Controls</h2>",
            f"<p>Mode {escape(mode)}. Auto-publish is {auto}. "
            f"Paused {escape(str(settings['paused']).lower())}. "
            f"Emergency stop {escape(str(settings['emergency_stop']).lower())}. "
            f"Duration {escape(str(settings['target_duration_seconds']))} seconds.</p>",
            '<form method="post" action="/controls/pause"><button type="submit">Pause</button></form>',
            '<form method="post" action="/controls/resume"><button type="submit">Resume</button></form>',
            '<form method="post" action="/runs/manual"><button type="submit">Run today</button></form>',
            '<form method="post" action="/controls/emergency-stop"><button type="submit">Emergency stop</button></form>',
            '<form method="post" action="/controls/clear-emergency-stop"><button type="submit">Clear emergency stop</button></form>',
            '<form method="post" action="/controls/mode">',
            '<input type="hidden" name="mode" value="autonomous">',
            '<button type="submit">Turn auto-publish on</button></form>',
            '<form method="post" action="/controls/mode">',
            '<input type="hidden" name="mode" value="approval">',
            '<button type="submit">Turn auto-publish off</button></form>',
            '<form method="post" action="/controls/schedule">',
            f'<label>Frequency <input name="frequency" value="{escape(str(settings["frequency"]))}"></label>',
            f'<label>Local time <input name="local_time" value="{escape(str(settings["local_time"]))}"></label>',
            f'<label>Duration <input name="target_duration_seconds" value="{escape(str(settings["target_duration_seconds"]))}"></label>',
            '<button type="submit">Save schedule</button></form>',
            "<p>This page cannot mark a publish attempt published.</p>",
            "</section>",
        ]
    )


def _niches(niches: object) -> str:
    rows = []
    for niche in niches:  # type: ignore[union-attr]
        slug = escape(str(niche["slug"]))
        title = escape(str(niche["title"]))
        excluded = bool(niche["excluded"])
        action = "false" if excluded else "true"
        label = "Include" if excluded else "Exclude"
        rows.append(
            "<tr>"
            f"<td>{slug}</td><td>{title}</td><td>{'excluded' if excluded else 'included'}</td>"
            f'<td><form method="post" action="/controls/niches/{slug}">'
            f'<input type="hidden" name="excluded" value="{action}">'
            f'<button type="submit">{label}</button></form></td></tr>'
        )
    body = "".join(rows) or "<tr><td>No niches</td></tr>"
    return f"<section><h2>Niches</h2><table>{body}</table></section>"


def _today(today: object) -> str:
    if not isinstance(today, dict):
        return "<section><h2>Today</h2><p>No run is queued for today.</p></section>"
    topic = today.get("topic") or {}
    niche = today.get("niche") or {}
    score = today.get("score") or {}
    script = today.get("script") or {}
    approved = today.get("approved_at")
    approve = (
        f"<p>Approved {escape(str(approved))}.</p>"
        if approved
        else (
            f'<form method="post" action="/controls/runs/{escape(str(today["run_id"]))}/approve">'
            '<button type="submit">Approve</button></form>'
        )
    )
    return "\n".join(
        [
            "<section><h2>Today</h2>",
            f"<p>Run {escape(str(today['run_id']))} status {escape(str(today['status']))}.</p>",
            f"<p>Niche {escape(str(niche.get('title', '')))} ({escape(str(niche.get('slug', '')))}).</p>",
            f"<p>Topic {escape(str(topic.get('title', '')))} "
            f"{escape(str(topic.get('canonical_url', '')))} "
            f"state {escape(str(topic.get('state', '')))}.</p>",
            _sources(today.get("sources") or []),
            _score(score),
            _script(script),
            _stages(today.get("stages") or []),
            f"<p>Preview {escape(str(today.get('preview_url') or ''))}</p>",
            _publish(today.get("publish") or []),
            approve,
            _audit(today.get("audit") or []),
            "</section>",
        ]
    )


def _sources(sources: object) -> str:
    rows = []
    for source in sources:  # type: ignore[union-attr]
        rows.append(
            "<tr>"
            f"<td>{escape(str(source['adapter_id']))}</td>"
            f"<td>{escape(str(source['canonical_url']))}</td>"
            f"<td>{escape(str(source['fetched_at'] or ''))}</td>"
            "</tr>"
        )
    return "<h3>Sources</h3><table>" + "".join(rows) + "</table>"


def _score(score: object) -> str:
    if not isinstance(score, dict) or not score:
        return "<h3>Score</h3><p>No score.</p>"
    weights = score.get("weights") or {}
    cells = []
    for name in (
        "freshness",
        "audience_interest",
        "technology_relevance",
        "uniqueness",
        "video_potential",
    ):
        cells.append(
            f"<td>{escape(name)} {escape(str(score.get(name)))} "
            f"weight {escape(str(weights.get(name, '')))}</td>"
        )
    gates = []
    for gate in score.get("gates") or []:
        gates.append(
            f"<li>{escape(str(gate['state']))}: {escape(str(gate['title']))}</li>"
        )
    return (
        "<h3>Score</h3><table><tr>"
        + "".join(cells)
        + f"</tr></table><p>Total {escape(str(score.get('total')))}. "
        f"Eligible {escape(str(score.get('eligible')).lower())}.</p>"
        + "<ul>"
        + "".join(gates)
        + "</ul>"
    )


def _script(script: object) -> str:
    if not isinstance(script, dict) or not script:
        return "<h3>Script</h3><p>No script.</p>"
    lines = [
        f"<p>{escape(name)}: {escape(str(script.get(name, '')))}</p>"
        for name in ("hook", "what_happened", "why_it_matters", "practical_example", "cta")
    ]
    lines.append(f"<p>Word count {escape(str(script.get('word_count')))}</p>")
    return "<h3>Script</h3>" + "".join(lines)


def _stages(stages: object) -> str:
    rows = []
    for stage in stages:  # type: ignore[union-attr]
        rows.append(
            f"<li>{escape(str(stage['position']))} {escape(str(stage['stage']))} "
            f"{escape(str(stage['status']))}</li>"
        )
    return "<h3>Stages</h3><ol>" + "".join(rows) + "</ol>"


def _publish(rows: object) -> str:
    body = []
    for row in rows:  # type: ignore[union-attr]
        status = row.get("status")
        shown = escape(str(status)) if status else "no attempt"
        css = escape(str(status)) if status else ""
        body.append(
            "<tr>"
            f"<td>{escape(str(row['platform']))}</td>"
            f'<td class="{css}" data-status="{css}">{shown}</td>'
            f"<td>{escape(str(row.get('provider_post_id') or ''))}</td>"
            f"<td>{escape(str(row.get('confirmed_url') or ''))}</td>"
            "</tr>"
        )
    return (
        "<h3>Publish</h3><table><tr><th>Platform</th><th>Status</th>"
        "<th>Provider post</th><th>Confirmed URL</th></tr>"
        + "".join(body)
        + "</table>"
    )


def _audit(events: object) -> str:
    rows = []
    for event in events:  # type: ignore[union-attr]
        rows.append(
            f"<li>{escape(str(event.get('at') or ''))} "
            f"{escape(str(event.get('stage') or ''))} "
            f"{escape(str(event.get('event') or ''))}</li>"
        )
    return "<h3>Audit log</h3><ul>" + "".join(rows) + "</ul>"


def _history(history: object) -> str:
    rows = []
    for run in history:  # type: ignore[union-attr]
        statuses = ", ".join(
            f"{item['platform']} {item['status']}"
            for item in run["publish"]
            if item.get("status")
        )
        rows.append(
            "<tr>"
            f"<td>{escape(str(run['local_date']))}</td>"
            f"<td>{escape(str(run['topic'] or ''))}</td>"
            f"<td>{escape(str(run['score_total'] or ''))}</td>"
            f"<td>{escape(str(run['status']))}</td>"
            f"<td>{escape(statuses)}</td>"
            "</tr>"
        )
    return (
        "<section><h2>History</h2><table><tr><th>Date</th><th>Topic</th>"
        "<th>Score</th><th>Run</th><th>Publish</th></tr>"
        + "".join(rows)
        + "</table></section>"
    )
