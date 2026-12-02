"""HTML report + results.json for a test run."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, select_autoescape

from .models import TestResult

TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ r.name }} - {{ r.status|upper }}</title>
<style>
 :root { --bg:#f7f7f5; --card:#fff; --ink:#1d1d1b; --muted:#6b6b66; --line:#e4e4df;
         --pass:#1f7a4d; --fail:#b3261e; --err:#9a6700; --ai:#3b5bdb; --replay:#2b8a3e; }
 @media (prefers-color-scheme: dark) { :root { --bg:#161615; --card:#1f1f1d; --ink:#ececea; --muted:#9a9a94; --line:#33332f; } }
 * { box-sizing: border-box; }
 body { margin:0; font:15px/1.5 system-ui, -apple-system, Segoe UI, sans-serif; background:var(--bg); color:var(--ink); }
 main { max-width: 1100px; margin: 0 auto; padding: 24px 16px 64px; }
 h1 { margin:0 0 4px; font-size: 24px; }
 .badge { display:inline-block; padding:2px 10px; border-radius:999px; color:#fff; font-weight:600; font-size:13px; }
 .passed { background:var(--pass); } .failed { background:var(--fail); } .error { background:var(--err); }
 .goal { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 16px; margin:16px 0; white-space:pre-wrap; }
 .verdict { font-size:16px; margin:8px 0 16px; }
 .stats { display:grid; grid-template-columns: repeat(auto-fit, minmax(150px,1fr)); gap:8px; margin:16px 0 24px; }
 .stat { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:10px 14px; }
 .stat b { display:block; font-size:18px; } .stat span { color:var(--muted); font-size:13px; }
 .step { display:grid; grid-template-columns: 220px 1fr; gap:16px; background:var(--card); border:1px solid var(--line);
         border-radius:10px; padding:12px; margin-bottom:12px; }
 .step img { width:100%; border-radius:6px; border:1px solid var(--line); }
 .mode { font-size:12px; font-weight:600; padding:1px 8px; border-radius:999px; color:#fff; }
 .mode.ai { background:var(--ai); } .mode.replay { background:var(--replay); }
 .meta { color:var(--muted); font-size:13px; }
 .note { color:var(--err); font-size:13px; }
 code { font-size:12px; background:var(--bg); padding:6px 8px; display:block; border-radius:6px; overflow-x:auto; white-space:pre-wrap; word-break:break-word; }
 video { width:100%; max-width:360px; border-radius:8px; }
 .els { margin-top:10px; } .els summary { cursor:pointer; color:var(--ai); font-size:13px; font-weight:600; }
 .ellist { list-style:none; margin:6px 0 0; padding:8px; background:var(--bg); border-radius:6px; max-height:360px; overflow:auto;
           font:12px/1.5 ui-monospace, Consolas, monospace; }
 .ellist li { white-space:pre-wrap; word-break:break-word; padding:1px 4px; border-radius:4px; }
 .ellist li.picked { background:var(--ai); color:#fff; font-weight:700; }
 .ellist .tick { margin-right:6px; }
 @media (max-width: 640px) { .step { grid-template-columns: 1fr; } .step img { max-width:260px; } }
</style></head>
<body><main>
 <h1>{{ r.name }} <span class="badge {{ r.status }}">{{ r.status|upper }}</span></h1>
 <div class="meta">{{ generated }} · device {{ r.device }}{% if r.model %} · model {{ r.model }}{% endif %}{% if r.test_file %} · {{ r.test_file }}{% endif %}</div>
 <div class="goal"><b>Goal</b><br>{{ r.goal }}</div>
 <div class="verdict"><b>Verdict:</b> {{ r.verdict }}</div>
 <div class="stats">
  <div class="stat"><b>{{ r.steps|length }}</b><span>steps ({{ replayed }} replayed, {{ r.steps|length - replayed }} AI)</span></div>
  <div class="stat"><b>{{ '%.1f'|format(r.duration_s) }} s</b><span>duration</span></div>
  <div class="stat"><b>{{ '{:,}'.format(r.input_tokens + r.output_tokens) }}</b><span>tokens ({{ '{:,}'.format(r.input_tokens) }} in / {{ '{:,}'.format(r.output_tokens) }} out)</span></div>
  <div class="stat"><b>${{ '%.4f'|format(r.cost_usd) }}</b><span>estimated cost</span></div>
 </div>
 {% if r.video %}<p><b>Recording:</b> <a href="{{ r.video }}">{{ r.video }}</a></p>
 <video src="{{ r.video }}" controls preload="metadata"></video>{% endif %}
 <h2>Steps</h2>
 {% for s in r.steps %}
 <div class="step">
  <a href="{{ s.screenshot }}"><img src="{{ s.screenshot }}" alt="Screenshot before step {{ s.n }}" loading="lazy"></a>
  <div>
   <div><b>Step {{ s.n }}</b> <span class="mode {{ s.mode }}">{{ 'REPLAY' if s.mode == 'replay' else 'AI' }}</span>
     <span class="meta">· {{ '%.1f'|format(s.duration_s) }} s{% if s.tokens %} · {{ '{:,}'.format(s.tokens) }} tokens · ${{ '%.4f'|format(s.cost_usd) }}{% endif %}</span></div>
   <p><b>{{ s.description }}</b></p>
   {% if s.reason %}<p>{{ s.reason }}</p>{% endif %}
   {% if s.note %}<p class="note">{{ s.note }}</p>{% endif %}
   <code>{{ s.action | tojson }}</code>
   {% set e = els.get(s.n) %}
   {% if e %}
   <details class="els"{% if r.status != 'passed' and loop.last %} open{% endif %}>
    <summary>Screen elements ({{ e.count }}){% if s.target is not none %} · acted on [{{ s.target }}]{% endif %}</summary>
    <p class="meta">The numbered list the AI received with this screenshot. Positions are in AI-image pixels.</p>
    <ol class="ellist">{% for ln in e.lines %}<li{% if ln.picked %} class="picked"{% endif %}>{% if ln.picked %}<span class="tick">&#10003;</span>{% endif %}{{ ln.text }}</li>{% endfor %}</ol>
   </details>
   {% endif %}
  </div>
 </div>
 {% endfor %}
</main></body></html>
"""

_env = Environment(autoescape=select_autoescape(default=True, default_for_string=True))
_template = _env.from_string(TEMPLATE)


_INDEX = re.compile(r"^\[(\d+)\]")


def _step_elements(result: TestResult, run_dir: Path) -> dict[int, dict]:
    """Per step: the numbered element list the AI saw (already redacted), and whether each line was acted on."""
    out = {}
    for s in result.steps:
        path = Path(s.elements) if s.elements else run_dir / f"step_{s.n:02d}" / "elements.txt"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        lines = []
        for line in text.splitlines():
            m = _INDEX.match(line)
            lines.append({"text": line, "picked": bool(m) and s.target is not None and int(m.group(1)) == s.target})
        count = sum(1 for ln in lines if _INDEX.match(ln["text"]))
        out[s.n] = {"lines": lines, "count": count}
    return out


def write_report(result: TestResult) -> Path:
    run_dir = Path(result.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "results.json").write_text(json.dumps(result.to_dict(), indent=2, default=str), encoding="utf-8")
    html = _template.render(r=result, replayed=result.replayed_steps, els=_step_elements(result, run_dir),
                            generated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    path = run_dir / "report.html"
    path.write_text(html, encoding="utf-8")
    return path
