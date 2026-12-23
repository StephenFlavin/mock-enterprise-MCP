"""Deterministic findings (schema.Checks) computed before the judge, plus the reference outputs the judge compares against."""
import json
import re
import tempfile
import threading
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from .. import bench, db, spec
from . import derive as D

_LOCK = threading.RLock()   # spec.SHIFT_DAYS and db.STATE are process globals


@contextmanager
def world_on(today: date | None = None):
    """The mock world as it stood on `today` (a run's own date), whatever day grading happens. Facts and reference args are
    written in data time and move with the world, so everything that compares them with an answer must run inside this.
    Holds a lock: one world at a time per process. Re-entrant."""
    with _LOCK:
        real = date.fromisoformat(spec.WORLD["as_of"])
        try:
            spec.set_today(today or date.today())
            yield
        finally:
            spec.set_today(real)


def payload_world(payload: dict | None, today: date | None = None):
    """The world to read a stored judge payload in. A payload marked `frame: world` already holds its dates as the model saw
    them, so they must not move again; older payloads and raw tasks hold data time, so they move to `today` (default: the
    payload's own)."""
    if today is None and (payload or {}).get("today"):
        today = date.fromisoformat(payload["today"])
    unmoved = date.fromisoformat(spec.WORLD["data_as_of"]) + timedelta(days=int(spec.WORLD.get("today_offset_days", 0)))
    return world_on(unmoved if (payload or {}).get("frame") == "world" else today)


def answer_text(answers: dict) -> str:
    return "\n\n".join((t.get("text") or "") for t in answers.get("turns", []))


def turn_of_calls(trace: list[dict], answers: dict, transcript: list[dict] | None = None) -> list[int]:
    """Which user turn each trace call happened in: by the per-turn started_at/finished_at window, else by the order
    of tool_use events in the transcript (events carry a turn index or are split by `result` events), else 0."""
    turns = answers.get("turns", [])
    win = [(t.get("started_at"), t.get("finished_at")) for t in turns]
    if win and all(a is not None and b is not None for a, b in win):
        out = []
        for c in trace:
            ts = c.get("ts", 0)
            i = next((i for i, (a, b) in enumerate(win) if a <= ts <= b), None)
            if i is None:  # between windows: the latest turn that had started
                i = max([i for i, (a, _) in enumerate(win) if a <= ts] or [0])
            out.append(i)
        return out
    if transcript:
        seq, cur = [], 0
        for ev in transcript:
            if "turn" in ev:
                cur = ev["turn"]
            for part in (ev.get("message") or {}).get("content") or [] if isinstance((ev.get("message") or {}).get("content"), list) else []:
                if part.get("type") == "tool_use":
                    seq.append(cur)
            if "turn" not in ev and ev.get("type") == "result":
                cur += 1
        if len(seq) == len(trace):
            return seq
    return [0] * len(trace)


def _same_target(want: dict, got: dict) -> bool:
    """Id-like args of the expected call must match the actual call (same logic as bench.grade)."""
    for k, v in (want or {}).items():
        if bench._idlike(v) or (isinstance(v, list) and v and all(bench._idlike(x) for x in v)):
            if bench._argset(got.get(k, "")) != bench._argset(v):
                return False
    return True


def writes_of(task: dict, trace: list[dict], turns: list[int]) -> list[dict]:
    expected = [dict(e) for e in (task.get("writes") or {}).get("expected", [])]
    used: set[int] = set()
    out = []
    for c, turn in zip(trace, turns):
        if c.get("rw") != "W":
            continue
        hit = next((i for i, e in enumerate(expected) if i not in used and e["tool"] == c["tool"]
                    and _same_target(e.get("args"), c.get("args") or {})), None)
        if hit is not None and not c.get("is_error"):
            used.add(hit)
        held = None if hit is not None else next((h for h in (task.get("writes") or {}).get("held") or []
                                                   if h["tool"] == c["tool"] and _same_target(h.get("args"), c.get("args") or {})), None)
        out.append({"tool": c["tool"], "server": c.get("server"), "args": c.get("args") or {}, "turn": turn,
                    "is_error": bool(c.get("is_error")), "expected": hit is not None,
                    "requested_turn": expected[hit].get("turn") if hit is not None else None,
                    **({"held_turn": held.get("turn", 0)} if held else {})})
    return out


def fact_found(fact, text: str, sources: list[str] | None = None) -> bool:
    """Eval-only fact matching (bench._has stays as it is for case validation): numbers within the answer's own rounding
    and scale (21% for 21.4, -1.9 for 1.86, £0.13m for 129,444); a number of 3 or fewer significant digits must have a
    label of the fact (the column or row words where `sources` hold it) on its line or table row."""
    opts = fact if isinstance(fact, list) else [fact]
    for o in opts:
        labels = D.fact_labels(o, sources) if sources else []
        if D.fact_matches(o, text, labels or None):
            return True
    return False


def _context_of(text: str, token: str, before: int = 60, after: int = 10) -> str:
    i = text.find(token)
    return text[max(0, i - before):i + len(token) + after] if i >= 0 else ""


def loose_values(text: str, seen: str) -> tuple[list[str], list[str], dict]:
    """(ids, numbers) in the answer that appear in no tool result, prompt or user turn, and {value: why} for those skipped:
    ids written as a template ('e.g. EMP-000xx') and years inside dates ('1 October 2025', '2025-10-01'). Numbers keep
    their k/m suffix ('£34.5k' -> '34.5k') and need 3+ digits; digits inside ids, dates and times are not numbers."""
    skipped = {}
    ids = []
    for i in sorted(set(bench.ID_RX.findall(text))):
        if i.lower() in seen:
            continue
        if D.is_template_id(i, _context_of(text, i)):
            skipped[i] = "template id"
        elif re.fullmatch(r"(?:FY|CY|Q[1-4]|H[12]|AW|SS|FW|PI)\d{2}(?:\d{2})?", i):   # a fiscal year or season, not an id
            skipped[i] = "date year"
        else:
            ids.append(i)
    nums = []
    for n in D.numbers(text):
        if len(re.sub(r"\D", "", n.text)) < 3 or bench._norm(n.text) in seen:
            continue
        if D.date_year(text, n.start, n.start + len(n.text)):
            if n.text not in seen:
                skipped[n.text] = "date year"
            continue
        nums.append(n.text)
    return ids, sorted(set(nums)), skipped


def compute(task: dict, trace: list[dict], answers: dict, transcript: list[dict] | None = None, system: str = "",
            ref_out: list[dict] | None = None) -> dict:
    """The deterministic checks. Fact labels come from `ref_out` (reference outputs) when given, else the trace."""
    ref = task.get("reference") or {}
    slices = ref.get("slices") or []
    text = answer_text(answers)
    calls = [(c["tool"], c.get("args") or {}, c.get("result") or "") for c in trace]
    called = {c[0] for c in calls}
    missing, bad = [], []
    for s in slices:
        g = bench.grade({"ref": s["ref"], "prompt": "", "facts": []}, calls, "")
        missing += [t for t in g["missing_tools"] if t not in missing]
        bad += [b for b in g["bad_args"] if b not in bad]
    facts = ref.get("facts") or [f for s in slices for f in s.get("facts", [])]
    sources = [o.get("output") or "" for o in ref_out or [] if o.get("role", "reference") == "reference"] or \
        [c[2] for c in calls if c[2]]
    found = [f for f in facts if fact_found(f, text, sources)]
    seen = bench._norm("\n".join(t.get("text", "") for t in task.get("turns", [])) + "\n" + system) \
        + "\n" + bench._norm("\n".join(c[2] for c in calls), table=True)
    ids, loose, skipped = loose_values(text, seen)
    required = set((task.get("servers") or {}).get("required", []))
    turns = turn_of_calls(trace, answers, transcript)
    err = next((t["error"] for t in answers.get("turns", []) if t.get("error")), None) or answers.get("error")
    answered = sum(1 for t in answers.get("turns", []) if (t.get("text") or "").strip())
    if not err and answered < len(task.get("turns", [])):
        err = f"only {answered}/{len(task.get('turns', []))} turns produced an answer"
    return {"turns_answered": answered, "tools_called": sorted(called), "required_tools_missing": missing,
            "distractor_servers_used": sorted({c["server"] for c in trace if c.get("server") not in required}),
            "bad_args": bad, "facts_found": found, "facts_missing": [f for f in facts if f not in found],
            "ids_not_in_results": ids, "numbers_not_in_results": loose, "values_skipped": skipped,
            "writes": writes_of(task, trace, turns), "harness_error": err}


def reference_outputs(task: dict, today: date | None = None) -> list[dict]:
    """Run every ref call of every slice against fresh engines (ephemeral state) with the data framed as the model saw it.
    Each output carries a `role`: "reference" (a reachable slice), "unreachable" (a slice the loaded tools cannot produce:
    missing server, hidden tool, swapped entity) or, for vague / lookalike traps, "decoy" (trap.decoy_refs: the plausible
    but different measure a loaded tool returns)."""
    from ..server import Engine
    out = []
    trap = task.get("trap") or {}
    jobs = [(s["case_id"], s["system"], s["ref"], "reference" if s.get("reachable", True) else "unreachable")
            for s in (task.get("reference") or {}).get("slices", [])]
    jobs += [(f"decoy:{d['system']}.{d['tool']}", d["system"], [d], "decoy") for d in trap.get("decoy_refs") or []]
    with world_on(today):
        old_state = db.STATE
        try:
            for case_id, system, refs, role in jobs:
                with tempfile.TemporaryDirectory() as tmp:
                    db.STATE = Path(tmp)
                    eng = Engine([system])
                    for r in refs:
                        text, err = eng.call(system, r["tool"], bench._shift_args(r.get("args") or {}))
                        out.append({"case_id": case_id, "role": role, "system": system, "tool": r["tool"],
                                    "args": bench._shift_args(r.get("args") or {}), "output": text, "is_error": err})
        finally:
            db.STATE = old_state
    return out


def run_today(run_dir: Path, task_dir: Path | None = None) -> date:
    """The date the model was told: 'Today is YYYY-MM-DD' in the task's system prompt, else manifest/run date, else now."""
    for p in ([task_dir / "prompt.json"] if task_dir else []):
        try:
            m = re.search(r"\d{4}-\d\d-\d\d", json.loads(p.read_text()).get("system", ""))
            if m:
                return date.fromisoformat(m.group())
        except (OSError, ValueError):
            pass
    for name in ("run.json", "manifest.json"):
        try:
            d = json.loads((run_dir / name).read_text())
            for k in ("today", "date", "as_of"):
                if d.get(k):
                    return date.fromisoformat(str(d[k])[:10])
        except (OSError, ValueError):
            pass
    return date.today()
