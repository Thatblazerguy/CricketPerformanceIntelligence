"""Game-style profiling from ball-by-ball sequences.

Where the career benchmarks say *how much* a player scores or concedes, this module
describes *how*: the shape of an innings (start vs acceleration), the scoring mix,
how a batter responds to dot-ball pressure, where in a game they arrive and
thrive, how a bowler is used (phase, spell position), how they take wickets and
how disciplined they are. Each trait is benchmarked against the format/gender
peer group as a percentile so labels like "aggressive" mean something concrete.

All functions are pure: they take innings dicts already loaded from the database
(see ``app.api.routes.insights.player_game_style``) so they can be unit tested.
Undefined ratios are ``None``; nothing is imputed.

Innings dict shape::

    {"innings_id", "match_id", "innings_number", "match_format",
     "deliveries": [{"over", "seq", "batter", "non_striker", "bowler",
                     "batter_runs", "total_runs", "bowling_runs", "faced", "legal",
                     "four", "six", "phase", "extras": set[str],
                     "wickets": [{"player_out", "type", "batter_dismissed", "bowler_wicket"}]}]}
"""
from __future__ import annotations

from collections import defaultdict
from statistics import median
from typing import Dict, Iterable, List, Optional, Sequence

from app.analytics.insights import percentile_rank, ratio

LIMITED = {"T20", "T20I", "ODI", "ODM"}
SHORT = {"T20", "T20I"}

# Ball-in-innings buckets (balls the batter has faced) used for the tempo curve.
TEMPO_BUCKETS = {
    "short": [(1, 5), (6, 10), (11, 20), (21, 30), (31, None)],
    "one_day": [(1, 10), (11, 20), (21, 40), (41, 70), (71, None)],
    "long": [(1, 20), (21, 50), (51, 100), (101, 200), (201, None)],
}
SETTLE_BALLS = {"short": 10, "one_day": 20, "long": 30}
CONVERSIONS = {"short": [(25, 50)], "one_day": [(30, 50), (50, 100)], "long": [(30, 50), (50, 100)]}
NOT_A_DISMISSAL = {"retired hurt", "retired not out"}
PHASES = ("powerplay", "middle", "death")
MIN_SPLIT_BALLS = 30


def format_family(fmt: Optional[str]) -> str:
    f = (fmt or "").upper()
    if f in SHORT:
        return "short"
    if f in {"ODI", "ODM"}:
        return "one_day"
    return "long"


def bowler_family(style: Optional[str], kind: Optional[str]) -> Optional[str]:
    """Collapse a stored bowling style to a tactical family."""
    s = (style or "").lower()
    if "off break" in s or "offbreak" in s:
        return "Off-spin"
    if "leg break" in s or "legbreak" in s or "googly" in s or "wrist" in s or "chinaman" in s:
        return "Wrist spin"
    if "orthodox" in s or "slow left" in s:
        return "Left-arm finger spin"
    if any(k in s for k in ("fast", "medium", "seam", "pace")):
        return "Left-arm pace" if s.startswith("left") else "Right-arm pace"
    k = (kind or "").lower()
    if k == "pace":
        return "Pace (arm unknown)"
    if k == "spin":
        return "Spin (type unknown)"
    return None


def _bucket_label(lo: int, hi: Optional[int]) -> str:
    return f"{lo}+" if hi is None else f"{lo}–{hi}"


def _bucket_of(n: int, buckets) -> int:
    for i, (lo, hi) in enumerate(buckets):
        if n >= lo and (hi is None or n <= hi):
            return i
    return len(buckets) - 1


def _is_out(w: dict, pid: str) -> bool:
    return w.get("player_out") == pid and w.get("batter_dismissed") and (w.get("type") or "").lower() not in NOT_A_DISMISSAL


def _bat_line(balls: int, runs: int, outs: int, fours: int = 0, sixes: int = 0, dots: int = 0, **extra) -> dict:
    return {"balls": balls, "runs": runs, "dismissals": outs, "fours": fours, "sixes": sixes, "dots": dots,
            "strike_rate": ratio(runs, balls, 100), "average": ratio(runs, outs),
            "balls_per_dismissal": ratio(balls, outs, 1, 1),
            "boundary_percentage": ratio(fours + sixes, balls, 100), "dot_percentage": ratio(dots, balls, 100), **extra}


class _Acc:
    __slots__ = ("balls", "runs", "outs", "fours", "sixes", "dots")

    def __init__(self):
        self.balls = self.runs = self.outs = self.fours = self.sixes = self.dots = 0

    def ball(self, b: dict):
        self.balls += 1
        self.runs += b["batter_runs"]
        self.fours += int(bool(b["four"]))
        self.sixes += int(bool(b["six"]))
        self.dots += int(b["batter_runs"] == 0)

    def line(self, **extra) -> dict:
        return _bat_line(self.balls, self.runs, self.outs, self.fours, self.sixes, self.dots, **extra)


# =============================================================================== batting

def batting_innings_view(inns: dict, pid: str) -> Optional[dict]:
    """Reduce one innings to the batter's own ball sequence plus their arrival context."""
    order: Dict[str, int] = {}
    team_runs = team_wkts = team_legal = 0
    arrival = None
    seq: List[dict] = []
    out_at = None          # balls faced when dismissed
    out_type = None
    out_bowler = None
    for d in inns["deliveries"]:
        for p in (d["batter"], d["non_striker"]):
            if p and p not in order:
                order[p] = len(order) + 1
        if arrival is None and pid in (d["batter"], d["non_striker"]):
            arrival = {"runs": team_runs, "wickets": team_wkts, "legal_balls": team_legal, "position": order.get(pid)}
        if d["batter"] == pid and d["faced"]:
            seq.append(d)
        for w in d["wickets"]:
            if _is_out(w, pid) and out_at is None:
                out_at = max(len(seq), 1)
                out_type = w.get("type")
                out_bowler = d["bowler"] if w.get("bowler_wicket") else None
                if seq and seq[-1] is d:
                    d = {**d, "_out_here": True}
                    seq[-1] = d
        team_runs += d["total_runs"]
        team_legal += int(bool(d["legal"]))
        team_wkts += sum(1 for w in d["wickets"] if (w.get("type") or "").lower() not in NOT_A_DISMISSAL and w.get("player_out"))
    if arrival is None:
        return None
    return {
        "innings_id": inns["innings_id"], "match_id": inns.get("match_id"), "innings_number": inns.get("innings_number"),
        "format": inns.get("match_format"), "won": inns.get("won"), "arrival": arrival, "seq": seq,
        "runs": sum(b["batter_runs"] for b in seq), "balls": len(seq), "dismissed": out_at is not None,
        "out_at": out_at, "out_type": out_type, "out_bowler": out_bowler,
    }


def batting_profile(innings: Sequence[dict], pid: str, fmt: Optional[str], bowler_styles: Dict[str, tuple]) -> dict:
    fam = format_family(fmt)
    buckets = TEMPO_BUCKETS[fam]
    views = [v for v in (batting_innings_view(i, pid) for i in innings) if v]
    views = [v for v in views if v["balls"] or v["dismissed"]]
    overall = _Acc()
    tempo = [_Acc() for _ in buckets]
    phases = {p: _Acc() for p in PHASES}
    fam_acc: Dict[str, _Acc] = defaultdict(_Acc)
    streak_acc = {k: _Acc() for k in (0, 1, 2, 3)}       # dots immediately before this ball (3 = 3+)
    after_boundary = _Acc()
    run_counts = defaultdict(int)
    pressure_outs = 0
    outs_total = 0
    settle = SETTLE_BALLS[fam]
    start_acc, settled_acc = _Acc(), _Acc()
    balls_to_boundary: List[int] = []
    out_types = defaultdict(int)
    out_vs_family = defaultdict(int)

    for v in views:
        streak = 0
        prev_boundary = False
        first_boundary = None
        for i, b in enumerate(v["seq"], start=1):
            overall.ball(b)
            tempo[_bucket_of(i, buckets)].ball(b)
            if b.get("phase") in phases:
                phases[b["phase"]].ball(b)
            style = bowler_styles.get(b["bowler"]) if b.get("bowler") else None
            fam_name = bowler_family(*style) if style else None
            fam_acc[fam_name or "Unclassified"].ball(b)
            k = min(streak, 3)
            streak_acc[k].ball(b)
            if prev_boundary:
                after_boundary.ball(b)
            (start_acc if i <= settle else settled_acc).ball(b)
            run_counts[min(b["batter_runs"], 6)] += 1
            boundary = bool(b["four"] or b["six"])
            if boundary and first_boundary is None:
                first_boundary = i
            if b.get("_out_here"):
                streak_acc[k].outs += 1
                if prev_boundary:
                    after_boundary.outs += 1
                if streak >= 2:
                    pressure_outs += 1
            streak = streak + 1 if b["batter_runs"] == 0 else 0
            prev_boundary = boundary
        if first_boundary is not None:
            balls_to_boundary.append(first_boundary)
        if v["dismissed"]:
            outs_total += 1
            overall.outs += 1
            tempo[_bucket_of(v["out_at"], buckets)].outs += 1
            (start_acc if v["out_at"] <= settle else settled_acc).outs += 1
            out_types[v["out_type"] or "unknown"] += 1
            last = v["seq"][-1] if v["seq"] else None
            if last is not None and last.get("_out_here"):
                if last.get("phase") in phases:
                    phases[last["phase"]].outs += 1
                style = bowler_styles.get(last["bowler"]) if last.get("bowler") else None
                fn = (bowler_family(*style) if style else None) or "Unclassified"
                fam_acc[fn].outs += 1
                out_vs_family[fn] += 1

    tempo_rows = []
    for (lo, hi), acc in zip(buckets, tempo):
        tempo_rows.append(acc.line(label=_bucket_label(lo, hi), from_ball=lo, to_ball=hi,
                                   dismissal_share=ratio(acc.outs, outs_total, 100)))

    # Scoring mix (share of runs from each scoring shot).
    total_runs = overall.runs
    mix = []
    for r, label in ((1, "Singles"), (2, "Twos"), (3, "Threes"), (4, "Fours"), (6, "Sixes")):
        balls = run_counts.get(r, 0)
        if r == 4:
            balls = overall.fours
        elif r == 6:
            balls = overall.sixes
        runs = balls * r
        mix.append({"shot": label, "balls": balls, "runs": runs, "run_share": ratio(runs, total_runs, 100),
                    "ball_share": ratio(balls, overall.balls, 100)})
    rotation_balls = run_counts.get(1, 0) + run_counts.get(2, 0) + run_counts.get(3, 0)

    # Arrival situation splits.
    situations = _arrival_splits(views, fam)
    conversions = []
    for lo, hi in CONVERSIONS[fam]:
        reached = [v for v in views if v["runs"] >= lo]
        conv = sum(1 for v in reached if v["runs"] >= hi)
        conversions.append({"from": lo, "to": hi, "innings_reaching": len(reached), "converted": conv,
                            "rate": ratio(conv, len(reached), 100)})

    phase_rows = [phases[p].line(phase=p, ball_share=ratio(phases[p].balls, overall.balls, 100)) for p in PHASES] if fam != "long" else []
    families = sorted(((k, a) for k, a in fam_acc.items()), key=lambda kv: -kv[1].balls)
    family_rows = [a.line(family=k, ball_share=ratio(a.balls, overall.balls, 100)) for k, a in families]
    classified = sum(a.balls for k, a in fam_acc.items() if k != "Unclassified")

    totals = overall.line(innings=len(views))
    return {
        "innings": len(views),
        "totals": totals,
        "tempo": {"settle_balls": settle, "buckets": tempo_rows,
                  "start": start_acc.line(label=f"First {settle} balls"),
                  "settled": settled_acc.line(label=f"After {settle} balls"),
                  "acceleration": ratio(settled_acc.runs * start_acc.balls, start_acc.runs * settled_acc.balls) if start_acc.runs and settled_acc.balls else None,
                  "median_balls_to_first_boundary": median(balls_to_boundary) if balls_to_boundary else None,
                  "innings_without_boundary": sum(1 for v in views if v["balls"]) - len(balls_to_boundary)},
        "scoring_mix": {"shots": mix, "rotation_percentage": ratio(rotation_balls, overall.balls, 100),
                        "scoring_shot_percentage": ratio(overall.balls - overall.dots, overall.balls, 100),
                        "boundary_run_share": ratio(overall.fours * 4 + overall.sixes * 6, total_runs, 100),
                        "six_share_of_boundaries": ratio(overall.sixes, overall.fours + overall.sixes, 100),
                        "balls_per_boundary": ratio(overall.balls, overall.fours + overall.sixes, 1, 1),
                        "balls_per_six": ratio(overall.balls, overall.sixes, 1, 1)},
        "pressure": {"by_dot_streak": [streak_acc[k].line(streak="3+" if k == 3 else str(k),
                                                          dismissal_rate=ratio(streak_acc[k].outs, streak_acc[k].balls, 100))
                                       for k in (0, 1, 2, 3)],
                     "after_boundary": after_boundary.line(dismissal_rate=ratio(after_boundary.outs, after_boundary.balls, 100)),
                     "baseline_dismissal_rate": ratio(overall.outs, overall.balls, 100),
                     "dismissals_after_two_dots": pressure_outs,
                     "dismissals_after_two_dots_share": ratio(pressure_outs, outs_total, 100)},
        "phases": phase_rows,
        "bowler_families": {"rows": family_rows, "coverage_percentage": ratio(classified, overall.balls, 100)},
        "situations": situations,
        "conversions": conversions,
        "dismissal_types": [{"type": k, "count": n, "share": ratio(n, outs_total, 100)}
                            for k, n in sorted(out_types.items(), key=lambda kv: -kv[1])],
    }


def _arrival_splits(views: List[dict], fam: str) -> dict:
    def summarise(group: Iterable[dict], label: str) -> dict:
        g = list(group)
        runs = sum(v["runs"] for v in g)
        balls = sum(v["balls"] for v in g)
        outs = sum(1 for v in g if v["dismissed"])
        return {"label": label, "innings": len(g), "runs": runs, "balls": balls, "dismissals": outs,
                "average": ratio(runs, outs), "strike_rate": ratio(runs, balls, 100),
                "runs_per_innings": ratio(runs, len(g), 1, 1)}

    entry_over = [v["arrival"]["legal_balls"] / 6 for v in views]
    positions = [v["arrival"]["position"] for v in views if v["arrival"]["position"]]
    out: dict = {
        "typical_position": median(positions) if positions else None,
        "median_entry_over": round(median(entry_over), 1) if entry_over else None,
        "median_wickets_at_entry": median([v["arrival"]["wickets"] for v in views]) if views else None,
    }
    if fam == "short":
        stages = [("Opening (ball 1)", lambda b: b == 0), ("Powerplay (overs 1–6)", lambda b: 0 < b < 36),
                  ("Middle (overs 7–15)", lambda b: 36 <= b < 90), ("Death (overs 16–20)", lambda b: b >= 90)]
    elif fam == "one_day":
        stages = [("Opening (ball 1)", lambda b: b == 0), ("Powerplay (overs 1–10)", lambda b: 0 < b < 60),
                  ("Middle (overs 11–40)", lambda b: 60 <= b < 240), ("Death (overs 41–50)", lambda b: b >= 240)]
    else:
        stages = [("Opening (ball 1)", lambda b: b == 0), ("New ball (overs 1–20)", lambda b: 0 < b < 120),
                  ("Middle (overs 21–80)", lambda b: 120 <= b < 480), ("Older ball (80+)", lambda b: b >= 480)]
    out["by_entry_stage"] = [summarise((v for v in views if f(v["arrival"]["legal_balls"])), label) for label, f in stages]
    out["by_wickets_at_entry"] = [
        summarise((v for v in views if v["arrival"]["wickets"] <= 1), "0–1 down"),
        summarise((v for v in views if 2 <= v["arrival"]["wickets"] <= 3), "2–3 down"),
        summarise((v for v in views if v["arrival"]["wickets"] >= 4), "4+ down"),
    ]
    if fam in ("short", "one_day"):
        out["by_innings"] = [summarise((v for v in views if v["innings_number"] == 1), "Setting a total"),
                             summarise((v for v in views if v["innings_number"] == 2), "Chasing")]
    else:
        out["by_innings"] = [summarise((v for v in views if v["innings_number"] == n), f"Innings {n}") for n in (1, 2, 3, 4)]
    if any(v.get("won") is not None for v in views):
        out["by_result"] = [summarise((v for v in views if v.get("won") is True), "Team won"),
                            summarise((v for v in views if v.get("won") is False), "Team lost / no win")]
    return out


# =============================================================================== bowling

WORKLOAD_LABELS = {
    "short": {1: "1st over", 2: "2nd over", 3: "3rd over", 4: "4th over"},
    "one_day": {1: "Overs 1–3", 2: "Overs 4–6", 3: "Overs 7–10"},
    "long": {1: "1st–2nd of spell", 2: "3rd–4th of spell", 3: "5th–6th of spell", 4: "7th+ of spell"},
}


def _workload_slot(n: int, fam: str) -> int:
    if fam == "short":
        return min(n, 4)
    if fam == "one_day":
        return 1 if n <= 3 else 2 if n <= 6 else 3
    return min((n + 1) // 2, 4)

def bowling_profile(innings: Sequence[dict], pid: str, fmt: Optional[str]) -> dict:
    fam = format_family(fmt)
    legal = runs = dots = bounds = wkts = wides = noballs = 0
    phases = {p: defaultdict(int) for p in PHASES}
    by_over = defaultdict(lambda: defaultdict(int))
    spell_pos = defaultdict(lambda: defaultdict(int))
    spell_lengths: List[int] = []
    after_boundary = defaultdict(int)
    pressure_wkts = 0
    victim_pos = defaultdict(int)
    wkt_types = defaultdict(int)
    situ = {1: defaultdict(int), 2: defaultdict(int)}
    overs_total = 0
    over_phase: Dict[tuple, str] = {}
    slot_overs: List[tuple] = []     # (slot, phase, runs, legal) for phase-adjusted workload

    for inns in innings:
        order: Dict[str, int] = {}
        my_overs: Dict[int, dict] = {}
        streak = 0
        prev_boundary = False
        for d in inns["deliveries"]:
            for p in (d["batter"], d["non_striker"]):
                if p and p not in order:
                    order[p] = len(order) + 1
            if d["bowler"] != pid:
                continue
            o = my_overs.setdefault(d["over"], defaultdict(int))
            if d.get("phase") in phases:
                over_phase[(inns["innings_id"], d["over"])] = d["phase"]
            is_legal = bool(d["legal"])
            is_bound = bool(d["four"] or d["six"])
            dw = [w for w in d["wickets"] if w.get("bowler_wicket")]
            ex = d.get("extras") or set()
            wides += int("wides" in ex)
            noballs += int("noballs" in ex)
            runs += d["bowling_runs"]
            o["runs"] += d["bowling_runs"]
            o["wickets"] += len(dw)
            if is_legal:
                legal += 1
                o["legal"] += 1
                dot = d["bowling_runs"] == 0
                dots += int(dot)
                o["dots"] += int(dot)
                if prev_boundary:
                    after_boundary["balls"] += 1
                    after_boundary["dots"] += int(dot)
                    after_boundary["boundaries"] += int(is_bound)
                    after_boundary["runs"] += d["bowling_runs"]
                    after_boundary["wickets"] += len(dw)
            bounds += int(is_bound)
            o["boundaries"] += int(is_bound)
            ph = d.get("phase")
            if ph in phases:
                phases[ph]["legal"] += int(is_legal)
                phases[ph]["runs"] += d["bowling_runs"]
                phases[ph]["wickets"] += len(dw)
                phases[ph]["dots"] += int(is_legal and d["bowling_runs"] == 0)
                phases[ph]["boundaries"] += int(is_bound)
            n = inns.get("innings_number")
            if n in situ:
                situ[n]["legal"] += int(is_legal)
                situ[n]["runs"] += d["bowling_runs"]
                situ[n]["wickets"] += len(dw)
            for w in dw:
                wkts += 1
                wkt_types[w.get("type") or "unknown"] += 1
                if streak >= 2:
                    pressure_wkts += 1
                pos = order.get(w.get("player_out"))
                if pos:
                    victim_pos["Top order (1–3)" if pos <= 3 else "Middle order (4–7)" if pos <= 7 else "Lower order (8–11)"] += 1
            if is_legal:
                streak = streak + 1 if d["bowling_runs"] == 0 and not dw else 0
                prev_boundary = is_bound
        # Spells: a bowler continuing from either end bowls again within three overs; a longer gap starts a new spell.
        overs = sorted(my_overs)
        overs_total += len(overs)
        spell: List[int] = []
        for nth, ov in enumerate(overs, start=1):
            if spell and ov - spell[-1] > 3:
                spell_lengths.append(len(spell))
                spell = []
            spell.append(ov)
            # Limited overs: the bowler's nth over of the innings (workload); long format: nth over of the spell.
            pos = _workload_slot(nth if fam != "long" else len(spell), fam)
            for k, val in my_overs[ov].items():
                spell_pos[pos][k] += val
            spell_pos[pos]["overs"] += 1
            slot_overs.append((pos, over_phase.get((inns["innings_id"], ov)), my_overs[ov]["runs"], my_overs[ov]["legal"]))
            if fam != "long":
                for k, val in my_overs[ov].items():
                    by_over[ov][k] += val
                by_over[ov]["overs"] += 1
        if spell:
            spell_lengths.append(len(spell))

    def line(acc: dict, **extra) -> dict:
        lb = acc.get("legal", 0)
        return {"legal_balls": lb, "runs": acc.get("runs", 0), "wickets": acc.get("wickets", 0),
                "economy": ratio(acc.get("runs", 0), lb, 6), "strike_rate": ratio(lb, acc.get("wickets", 0), 1, 1),
                "average": ratio(acc.get("runs", 0), acc.get("wickets", 0)),
                "dot_percentage": ratio(acc.get("dots", 0), lb, 100),
                "boundary_percentage": ratio(acc.get("boundaries", 0), lb, 100), **extra}

    phase_rows = [line(phases[p], phase=p, ball_share=ratio(phases[p]["legal"], legal, 100)) for p in PHASES] if fam != "long" else []
    usage = [line(by_over[o], over=o + 1, overs=by_over[o]["overs"]) for o in sorted(by_over)]
    # Phase-adjusted: actual runs minus what this bowler concedes on average in the same phase, per over.
    phase_econ = {p: (phases[p]["runs"] * 6 / phases[p]["legal"]) if phases[p]["legal"] else None for p in PHASES}
    adj = defaultdict(lambda: [0.0, 0])
    for slot, ph, r, lb in slot_overs:
        if ph and phase_econ.get(ph) is not None and lb:
            adj[slot][0] += r - phase_econ[ph] * lb / 6
            adj[slot][1] += lb
    spell_rows = [line(spell_pos[k], position=WORKLOAD_LABELS[fam][k], overs=spell_pos[k]["overs"],
                       phase_adjusted_economy_delta=round(adj[k][0] * 6 / adj[k][1], 2) if adj[k][1] else None)
                  for k in sorted(spell_pos)]
    totals = line({"legal": legal, "runs": runs, "wickets": wkts, "dots": dots, "boundaries": bounds},
                  innings=len(innings), overs=overs_total)
    sit_labels = {1: "Bowling first", 2: "Defending a target"} if fam != "long" else {1: "Innings 1", 2: "Innings 2"}
    return {
        "innings": len(innings),
        "totals": totals,
        "phases": phase_rows,
        "usage_by_over": usage,
        "spells": {"count": len(spell_lengths), "average_length": ratio(sum(spell_lengths), len(spell_lengths), 1, 1),
                   "basis": "over_of_innings" if fam != "long" else "over_of_spell", "by_position": spell_rows},
        "pressure": {"after_boundary": {"balls": after_boundary["balls"],
                                        "dot_percentage": ratio(after_boundary["dots"], after_boundary["balls"], 100),
                                        "boundary_percentage": ratio(after_boundary["boundaries"], after_boundary["balls"], 100),
                                        "economy": ratio(after_boundary["runs"], after_boundary["balls"], 6),
                                        "wickets": after_boundary["wickets"]},
                     "wickets_after_two_dots": pressure_wkts,
                     "wickets_after_two_dots_share": ratio(pressure_wkts, wkts, 100)},
        "discipline": {"wides": wides, "no_balls": noballs,
                       "wides_per_100": ratio(wides, legal, 100), "no_balls_per_100": ratio(noballs, legal, 100),
                       "illegal_per_100": ratio(wides + noballs, legal, 100)},
        "wicket_profile": {
            "types": [{"type": k, "count": n, "share": ratio(n, wkts, 100)} for k, n in sorted(wkt_types.items(), key=lambda kv: -kv[1])],
            "stumps_share": ratio(wkt_types.get("bowled", 0) + wkt_types.get("lbw", 0), wkts, 100),
            "victims": [{"group": g, "count": victim_pos.get(g, 0), "share": ratio(victim_pos.get(g, 0), wkts, 100)}
                        for g in ("Top order (1–3)", "Middle order (4–7)", "Lower order (8–11)")],
        },
        "situations": [line(situ[n], label=sit_labels[n]) for n in (1, 2)],
    }


# =============================================================================== peers & traits

BAT_TRAITS = [
    # key, label, description, lower_is_better, limited_only
    ("strike_rate", "Scoring tempo", "Runs per 100 balls", False, False),
    ("boundary_percentage", "Boundary hitting", "Share of balls hit for 4 or 6", False, False),
    ("sixes_per_100", "Six power", "Sixes per 100 balls", False, False),
    ("rotation_percentage", "Strike rotation", "Share of balls scored as 1s, 2s or 3s", False, False),
    ("dot_percentage", "Dot avoidance", "Dot-ball share (fewer is better)", True, False),
    ("balls_per_dismissal", "Survival", "Balls faced per dismissal", False, False),
    ("start_strike_rate", "Fast starts", "Strike rate in the settling-in window", False, False),
    ("powerplay_strike_rate", "Powerplay intent", "Strike rate in the powerplay", False, True),
    ("death_strike_rate", "Finishing", "Strike rate at the death", False, True),
]
BOWL_TRAITS = [
    ("economy", "Run control", "Economy rate (lower is better)", True, False),
    ("strike_rate", "Wicket threat", "Balls per wicket (lower is better)", True, False),
    ("dot_percentage", "Dot pressure", "Dot-ball share of legal balls", False, False),
    ("boundary_percentage", "Boundary prevention", "Boundaries per legal ball (fewer is better)", True, False),
    ("illegal_per_100", "Discipline", "Wides + no-balls per 100 balls (fewer is better)", True, False),
    ("powerplay_economy", "New-ball control", "Powerplay economy", True, True),
    ("death_economy", "Death bowling", "Death-overs economy", True, True),
]


def batting_peer_metrics(row: dict) -> dict:
    """Same metric definitions for the player and every peer (row from the peer SQL)."""
    b = row.get("balls") or 0
    return {
        "strike_rate": ratio(row.get("runs"), b, 100),
        "boundary_percentage": ratio((row.get("fours") or 0) + (row.get("sixes") or 0), b, 100),
        "sixes_per_100": ratio(row.get("sixes"), b, 100),
        "rotation_percentage": ratio(row.get("rotation"), b, 100),
        "dot_percentage": ratio(row.get("dots"), b, 100),
        "balls_per_dismissal": ratio(b, row.get("dismissals"), 1, 1) if row.get("dismissals") else None,
        "start_strike_rate": ratio(row.get("start_runs"), row.get("start_balls"), 100) if (row.get("start_balls") or 0) >= 30 else None,
        "powerplay_strike_rate": ratio(row.get("pp_runs"), row.get("pp_balls"), 100) if (row.get("pp_balls") or 0) >= 30 else None,
        "death_strike_rate": ratio(row.get("death_runs"), row.get("death_balls"), 100) if (row.get("death_balls") or 0) >= 30 else None,
    }


def bowling_peer_metrics(row: dict) -> dict:
    lb = row.get("legal") or 0
    return {
        "economy": ratio(row.get("runs"), lb, 6),
        "strike_rate": ratio(lb, row.get("wickets"), 1, 1) if row.get("wickets") else None,
        "dot_percentage": ratio(row.get("dots"), lb, 100),
        "boundary_percentage": ratio(row.get("boundaries"), lb, 100),
        "illegal_per_100": ratio(row.get("illegal"), lb, 100),
        "powerplay_economy": ratio(row.get("pp_runs"), row.get("pp_legal"), 6) if (row.get("pp_legal") or 0) >= 30 else None,
        "death_economy": ratio(row.get("death_runs"), row.get("death_legal"), 6) if (row.get("death_legal") or 0) >= 30 else None,
    }


def trait_percentiles(own: dict, peers: List[dict], spec, limited: bool) -> List[dict]:
    out = []
    for key, label, desc, lower, limited_only in spec:
        if limited_only and not limited:
            continue
        pop = [p[key] for p in peers if p.get(key) is not None]
        val = own.get(key)
        out.append({"key": key, "label": label, "description": desc, "value": val,
                    "peer_median": round(median(pop), 2) if pop else None, "peer_count": len(pop),
                    "percentile": percentile_rank(val, pop, lower_is_better=lower) if len(pop) >= 10 else None,
                    "lower_is_better": lower})
    return out


def _pct(traits: List[dict], key: str) -> Optional[float]:
    return next((t["percentile"] for t in traits if t["key"] == key), None)


def batting_archetype(traits: List[dict], profile: dict, fam: str) -> dict:
    """Name the batter's style from trait percentiles; each tag lists the evidence that triggered it."""
    p = lambda k: _pct(traits, k)  # noqa: E731
    sr, bnd, six, rot, dot, surv = p("strike_rate"), p("boundary_percentage"), p("sixes_per_100"), p("rotation_percentage"), p("dot_percentage"), p("balls_per_dismissal")
    start, pp, death = p("start_strike_rate"), p("powerplay_strike_rate"), p("death_strike_rate")
    tags = []

    def tag(cond, name, why):
        if cond:
            tags.append({"tag": name, "why": why})

    ge = lambda v, t: v is not None and v >= t  # noqa: E731
    le = lambda v, t: v is not None and v <= t  # noqa: E731
    if fam == "long":
        tag(ge(surv, 70) and le(sr, 50), "Occupier", "Long stays at the crease with a below-median scoring rate")
        tag(ge(sr, 75) and ge(bnd, 65), "Counter-attacker", "Scores faster than most peers with frequent boundaries")
        tag(ge(rot, 70), "Accumulator", "Keeps the scoreboard moving with 1s, 2s and 3s")
        tag(ge(surv, 75) and ge(sr, 55), "Complete run-maker", "High survival without giving up scoring rate")
    else:
        share = {r["phase"]: r["ball_share"] or 0 for r in profile.get("phases", [])}
        tag(ge(pp, 75) and ge(bnd, 65) and share.get("powerplay", 0) >= 30, "Powerplay enforcer", "Exploits fielding restrictions with high boundary rate")
        tag(ge(death, 75) and ge(six, 60) and share.get("death", 0) >= 25, "Finisher", "Top-quartile death-overs strike rate with six-hitting power")
        tag(ge(surv, 70) and le(sr, 55) and ge(rot, 55), "Anchor", "Bats long and rotates strike while others attack")
        tag(ge(six, 80), "Six-hitter", "Clears the rope more often than four in five peers")
        tag(ge(rot, 75) and le(bnd, 50), "Strike rotator", "Scores through gaps rather than boundaries")
        tag(ge(sr, 75) and ge(surv, 60), "Elite all-phase scorer", "Fast scoring without a high dismissal rate")
        tag(ge(surv, 80) and ge(rot, 60) and not (ge(sr, 75)), "Innings builder", "Bats deep into innings, rotates strike and rarely gives it away")
        tag(le(start, 30) and (profile["tempo"].get("acceleration") or 0) >= 1.35, "Slow starter, late accelerator",
            "Bottom-third start that accelerates sharply once set")
        tag(ge(start, 75), "Fast starter", "Scores quickly from ball one")
        tag(ge(death, 80) and share.get("death", 0) < 25, "Late-innings accelerator", "Top-quintile death strike rate when still batting at the end")
    tag(ge(dot, 75), "Dot-ball averse", "Rarely lets the bowler build pressure")
    tag(le(dot, 25), "Dot-ball prone", "Faces more dots than three quarters of peers")
    primary = tags[0]["tag"] if tags else ("Aggressive" if ge(sr, 60) else "Measured" if sr is not None else None)
    return {"primary": primary, "tags": tags}


def bowling_archetype(traits: List[dict], profile: dict, fam: str) -> dict:
    p = lambda k: _pct(traits, k)  # noqa: E731
    ge = lambda v, t: v is not None and v >= t  # noqa: E731
    econ, sr, dot, disc = p("economy"), p("strike_rate"), p("dot_percentage"), p("illegal_per_100")
    pp, death = p("powerplay_economy"), p("death_economy")
    share = {r["phase"]: r["ball_share"] or 0 for r in profile.get("phases", [])}
    tags = []

    def tag(cond, name, why):
        if cond:
            tags.append({"tag": name, "why": why})

    tag(ge(sr, 70) and ge(econ, 60), "Complete threat", "Takes wickets often and keeps the scoring rate down")
    tag(ge(sr, 75) and not ge(econ, 50), "Strike bowler", "Wicket-taking rate is top-quartile; runs leak in return")
    tag(ge(econ, 75) and not ge(sr, 50), "Run controller", "Squeezes the scoring rate even when wickets don't come")
    tag(share.get("death", 0) >= 30 and ge(death, 55), "Death specialist", "Trusted at the death and economical there")
    tag(share.get("powerplay", 0) >= 40 and ge(pp, 55), "New-ball bowler", "Mostly bowls in the powerplay and controls it")
    tag(share.get("middle", 0) >= 60, "Middle-overs operator", "Most deliveries come between the powerplay and the death")
    tag(ge(dot, 75), "Pressure builder", "Dot-ball rate in the top quartile")
    tag(disc is not None and disc <= 20, "Extras risk", "Bowls more wides and no-balls than most peers")
    stumps = (profile.get("wicket_profile") or {}).get("stumps_share")
    tag(stumps is not None and stumps >= 35 and profile["totals"]["wickets"] >= 15, "Attacks the stumps",
        f"{stumps:.0f}% of wickets bowled or lbw")
    primary = tags[0]["tag"] if tags else None
    return {"primary": primary, "tags": tags}


# =============================================================================== scouting insights

def _ins(kind: str, title: str, detail: str, sample: int, unit: str, area: str) -> dict:
    conf = "high" if sample >= 300 else "medium" if sample >= 100 else "low"
    return {"kind": kind, "title": title, "detail": detail, "sample": sample, "sample_unit": unit, "confidence": conf, "area": area}


def batting_insights(profile: dict, traits: List[dict]) -> List[dict]:
    out: List[dict] = []
    t = profile["totals"]
    if not t["balls"]:
        return out
    base_sr = t["strike_rate"] or 0
    base_out = profile["pressure"]["baseline_dismissal_rate"]

    for tr in traits:
        pc = tr["percentile"]
        if pc is None or tr["value"] is None:
            continue
        v = f"{tr['value']:.1f}"
        if pc >= 80:
            out.append(_ins("strength", f"{tr['label']}: top {max(1, round(100 - pc))}% of peers",
                            f"{tr['description']}: {v} vs peer median {tr['peer_median']:.1f}", t["balls"], "balls", "benchmark"))
        elif pc <= 20:
            out.append(_ins("weakness", f"{tr['label']}: bottom {max(1, round(pc))}% of peers",
                            f"{tr['description']}: {v} vs peer median {tr['peer_median']:.1f}", t["balls"], "balls", "benchmark"))

    tempo = profile["tempo"]
    st, se = tempo["start"], tempo["settled"]
    if st["balls"] >= 60 and se["balls"] >= 60 and st["balls_per_dismissal"] and se["balls_per_dismissal"]:
        if se["balls_per_dismissal"] >= 1.6 * st["balls_per_dismissal"]:
            out.append(_ins("weakness", f"Vulnerable early: out every {st['balls_per_dismissal']:.0f} balls in the first {tempo['settle_balls']}",
                            f"Once set, a dismissal comes every {se['balls_per_dismissal']:.0f} balls. Attack straight away.",
                            st["balls"], "balls", "tempo"))
        elif st["balls_per_dismissal"] >= 1.3 * se["balls_per_dismissal"]:
            out.append(_ins("strength", "Safe starter",
                            f"Out every {st['balls_per_dismissal']:.0f} balls in the first {tempo['settle_balls']} — rarely gifts an early wicket.",
                            st["balls"], "balls", "tempo"))
    if tempo.get("acceleration") and st["balls"] >= 60 and se["balls"] >= 60:
        acc = tempo["acceleration"]
        if acc >= 1.4:
            out.append(_ins("neutral", f"Builds then accelerates ({acc:.2f}× scoring rate once set)",
                            f"SR {st['strike_rate']:.0f} in the first {tempo['settle_balls']} balls, {se['strike_rate']:.0f} afterwards.",
                            t["balls"], "balls", "tempo"))
        elif acc <= 1.05 and (st["strike_rate"] or 0) >= base_sr * 0.95:
            out.append(_ins("strength", "Scores at full tempo from the first ball",
                            f"SR {st['strike_rate']:.0f} in the first {tempo['settle_balls']} balls vs {se['strike_rate']:.0f} once set.",
                            st["balls"], "balls", "tempo"))

    streaks = {r["streak"]: r for r in profile["pressure"]["by_dot_streak"]}
    s3 = streaks.get("3+")
    if s3 and s3["balls"] >= 40 and base_out:
        rate = s3["dismissal_rate"] or 0
        if rate >= 1.6 * base_out:
            out.append(_ins("weakness", f"Dot-ball pressure: dismissal risk {rate / base_out:.1f}× after 3+ dots",
                            f"Out on {rate:.1f}% of balls after three dots vs {base_out:.1f}% overall. Bowl tight lines and deny singles.",
                            s3["balls"], "balls", "pressure"))
        elif (s3["boundary_percentage"] or 0) >= (t["boundary_percentage"] or 0) * 1.25 and rate <= base_out * 1.2:
            out.append(_ins("strength", "Breaks pressure with boundaries",
                            f"Finds the rope on {s3['boundary_percentage']:.1f}% of balls after three dots (overall {t['boundary_percentage']:.1f}%) without extra risk.",
                            s3["balls"], "balls", "pressure"))
    share = profile["pressure"].get("dismissals_after_two_dots_share")
    if share is not None and share >= 45 and t["dismissals"] >= 10:
        out.append(_ins("weakness", f"{share:.0f}% of dismissals follow two or more dots",
                        "Squeezing the scoring is the most reliable route to a wicket.", t["dismissals"], "dismissals", "pressure"))

    fams = [r for r in profile["bowler_families"]["rows"] if r["family"] != "Unclassified" and "unknown" not in r["family"] and r["balls"] >= 60]
    for r in fams:
        if base_sr and r["strike_rate"] is not None:
            if r["strike_rate"] >= base_sr * 1.18:
                out.append(_ins("strength", f"Targets {r['family'].lower()}", f"SR {r['strike_rate']:.0f} vs {base_sr:.0f} overall; out every {r['balls_per_dismissal'] or '—'} balls.",
                                r["balls"], "balls", "matchup"))
            elif r["strike_rate"] <= base_sr * 0.82:
                out.append(_ins("weakness", f"Held back by {r['family'].lower()}", f"SR {r['strike_rate']:.0f} vs {base_sr:.0f} overall.", r["balls"], "balls", "matchup"))
        bpd, overall_bpd = r["balls_per_dismissal"], t["balls_per_dismissal"]
        if bpd and overall_bpd and r["dismissals"] >= 4 and bpd <= overall_bpd * 0.7:
            out.append(_ins("weakness", f"Wicket-prone against {r['family'].lower()}",
                            f"Out every {bpd:.0f} balls vs every {overall_bpd:.0f} overall ({r['dismissals']} dismissals).", r["balls"], "balls", "matchup"))

    for c in profile["conversions"]:
        if c["innings_reaching"] >= 8 and c["rate"] is not None:
            if c["rate"] >= 45:
                out.append(_ins("strength", f"Converts starts: {c['rate']:.0f}% of {c['from']}s become {c['to']}s",
                                f"{c['converted']} of {c['innings_reaching']} innings.", c["innings_reaching"], "innings", "conversion"))
            elif c["rate"] <= 20:
                out.append(_ins("weakness", f"Gets in, gets out: only {c['rate']:.0f}% of {c['from']}s become {c['to']}s",
                                f"{c['converted']} of {c['innings_reaching']} innings.", c["innings_reaching"], "innings", "conversion"))

    sits = profile["situations"].get("by_innings", [])
    if len(sits) == 2 and all(s["innings"] >= 10 and s["average"] for s in sits):
        a, b = sits
        if b["average"] >= a["average"] * 1.25:
            out.append(_ins("strength", f"Better chasing (avg {b['average']:.1f} vs {a['average']:.1f})", f"SR {b['strike_rate'] or 0:.0f} chasing, {a['strike_rate'] or 0:.0f} setting.", b["innings"], "innings", "situation"))
        elif a["average"] >= b["average"] * 1.25:
            out.append(_ins("weakness", f"Less effective chasing (avg {b['average']:.1f} vs {a['average']:.1f})", f"SR {b['strike_rate'] or 0:.0f} chasing, {a['strike_rate'] or 0:.0f} setting.", b["innings"], "innings", "situation"))
    crisis = next((s for s in profile["situations"]["by_wickets_at_entry"] if s["label"] == "4+ down"), None)
    if crisis and crisis["innings"] >= 8 and crisis["average"] and t["average"]:
        if crisis["average"] >= t["average"] * 1.15:
            out.append(_ins("strength", f"Rebuilds after a collapse (avg {crisis['average']:.1f} arriving 4+ down)", "Scores more, not less, when the top order has failed.", crisis["innings"], "innings", "situation"))
        elif crisis["average"] <= t["average"] * 0.6:
            out.append(_ins("weakness", f"Struggles arriving 4+ down (avg {crisis['average']:.1f})", f"Overall average {t['average']:.1f}.", crisis["innings"], "innings", "situation"))
    return _rank(out)


def bowling_insights(profile: dict, traits: List[dict]) -> List[dict]:
    out: List[dict] = []
    t = profile["totals"]
    if not t["legal_balls"]:
        return out
    for tr in traits:
        pc = tr["percentile"]
        if pc is None or tr["value"] is None:
            continue
        if pc >= 80:
            out.append(_ins("strength", f"{tr['label']}: top {max(1, round(100 - pc))}% of peers",
                            f"{tr['description']}: {tr['value']:.2f} vs peer median {tr['peer_median']:.2f}", t["legal_balls"], "balls", "benchmark"))
        elif pc <= 20:
            out.append(_ins("weakness", f"{tr['label']}: bottom {max(1, round(pc))}% of peers",
                            f"{tr['description']}: {tr['value']:.2f} vs peer median {tr['peer_median']:.2f}", t["legal_balls"], "balls", "benchmark"))
    sp = [r for r in profile["spells"]["by_position"] if r["legal_balls"] >= 60]
    if len(sp) >= 2:
        first, last = sp[0], sp[-1]
        if first.get("phase_adjusted_economy_delta") is not None and last.get("phase_adjusted_economy_delta") is not None:
            # Limited overs: compare like with like (a 4th over is usually at the death).
            drift = last["phase_adjusted_economy_delta"] - first["phase_adjusted_economy_delta"]
            if drift >= 0.9:
                out.append(_ins("weakness", f"Gets more expensive with workload (+{drift:.2f} RPO, phase-adjusted)",
                                f"In the {last['position'].lower()} concedes {last['phase_adjusted_economy_delta']:+.2f} RPO vs own phase average, "
                                f"{first['phase_adjusted_economy_delta']:+.2f} in the {first['position'].lower()}.", last["legal_balls"], "balls", "spells"))
            elif drift <= -0.9:
                out.append(_ins("strength", f"Improves with workload ({drift:.2f} RPO, phase-adjusted)",
                                f"In the {last['position'].lower()} concedes {last['phase_adjusted_economy_delta']:+.2f} RPO vs own phase average.",
                                last["legal_balls"], "balls", "spells"))
        elif first["economy"] and last["economy"]:
            if last["economy"] >= first["economy"] + 1.0:
                out.append(_ins("weakness", f"Fades through a spell ({first['economy']:.2f} → {last['economy']:.2f} econ)",
                                f"Economy {last['position'].lower()} vs {first['position'].lower()}. Keep spells short.", last["legal_balls"], "balls", "spells"))
            elif last["economy"] <= first["economy"] - 0.6:
                out.append(_ins("strength", f"Gets better as a spell goes on ({first['economy']:.2f} → {last['economy']:.2f} econ)",
                                "Worth bowling through in long spells.", last["legal_balls"], "balls", "spells"))
    ab = profile["pressure"]["after_boundary"]
    base_dot = t["dot_percentage"] or 0
    if ab["balls"] >= 40 and ab["dot_percentage"] is not None:
        if ab["dot_percentage"] >= base_dot + 5:
            out.append(_ins("strength", f"Responds to being hit: {ab['dot_percentage']:.0f}% dots on the next ball",
                            f"Overall dot rate {base_dot:.0f}%.", ab["balls"], "balls", "pressure"))
        elif (ab["boundary_percentage"] or 0) >= (t["boundary_percentage"] or 0) * 1.4:
            out.append(_ins("weakness", f"Boundaries come in clusters ({ab['boundary_percentage']:.0f}% after a boundary)",
                            f"Overall boundary rate {t['boundary_percentage']:.0f}%. Length suffers once hit.", ab["balls"], "balls", "pressure"))
    pw = profile["pressure"]["wickets_after_two_dots_share"]
    if pw is not None and t["wickets"] >= 15 and pw >= 45:
        out.append(_ins("strength", f"Pressure wickets: {pw:.0f}% follow two or more dots", "Builds dot-ball pressure and cashes in.", t["wickets"], "wickets", "pressure"))
    victims = {v["group"]: v for v in profile["wicket_profile"]["victims"]}
    top = victims.get("Top order (1–3)")
    if top and t["wickets"] >= 15 and top["share"] is not None:
        if top["share"] >= 45:
            out.append(_ins("strength", f"Top-order hunter: {top['share']:.0f}% of wickets are batters 1–3", "Takes the wickets that shape an innings.", t["wickets"], "wickets", "wickets"))
        lower = victims.get("Lower order (8–11)")
        if lower and lower["share"] is not None and lower["share"] >= 40:
            out.append(_ins("neutral", f"Tail-heavy wickets: {lower['share']:.0f}% are batters 8–11", "Headline wicket totals overstate the threat to set batters.", t["wickets"], "wickets", "wickets"))
    disc = profile["discipline"]
    if disc["illegal_per_100"] is not None and t["legal_balls"] >= 300 and disc["illegal_per_100"] >= 6:
        out.append(_ins("weakness", f"{disc['illegal_per_100']:.1f} wides/no-balls per 100 balls", f"{disc['wides']} wides, {disc['no_balls']} no-balls.", t["legal_balls"], "balls", "discipline"))
    sits = profile["situations"]
    if all(s["legal_balls"] >= 120 and s["economy"] for s in sits):
        a, b = sits
        if abs(a["economy"] - b["economy"]) >= 0.8:
            better, worse = (a, b) if a["economy"] < b["economy"] else (b, a)
            out.append(_ins("neutral", f"More economical when {better['label'].lower()} ({better['economy']:.2f} vs {worse['economy']:.2f})",
                            f"Wickets every {better['strike_rate'] or '—'} vs {worse['strike_rate'] or '—'} balls.", min(a["legal_balls"], b["legal_balls"]), "balls", "situation"))
    return _rank(out)


def _rank(items: List[dict]) -> List[dict]:
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(items, key=lambda i: (order[i["confidence"]], -i["sample"]))


def tactical_plan(bat_ins: List[dict], bowl_ins: List[dict], bat_profile: Optional[dict], bowl_profile: Optional[dict]) -> dict:
    """Short, evidence-linked plan lines: how opponents should bowl to the batter, and how a captain should use the bowler."""
    vs_bat: List[str] = []
    if bat_profile and bat_profile["totals"]["balls"] >= 120:
        fams = [r for r in bat_profile["bowler_families"]["rows"] if r["family"] != "Unclassified" and r["balls"] >= 60 and r["strike_rate"]]
        fams = [r for r in fams if "unknown" not in r["family"]]
        if len(fams) >= 2:
            base_sr = bat_profile["totals"]["strike_rate"] or 1
            base_bpd = bat_profile["totals"]["balls_per_dismissal"] or 1e9
            score = lambda r: r["strike_rate"] / base_sr + (r["balls_per_dismissal"] or base_bpd * 1.5) / base_bpd  # noqa: E731
            worst = min(fams, key=score)
            if score(worst) <= 1.85:
                vs_bat.append(f"Bowl {worst['family'].lower()}: SR {worst['strike_rate']:.0f}, out every {worst['balls_per_dismissal'] or '—'} balls.")
        tempo = bat_profile["tempo"]
        if tempo["start"]["balls_per_dismissal"] and tempo["settled"]["balls_per_dismissal"] and tempo["start"]["balls_per_dismissal"] < tempo["settled"]["balls_per_dismissal"] * 0.75:
            vs_bat.append(f"Attack in the first {tempo['settle_balls']} balls with catchers in — the most likely time for a dismissal.")
        s3 = next((r for r in bat_profile["pressure"]["by_dot_streak"] if r["streak"] == "3+"), None)
        if s3 and s3["balls"] >= 40 and (s3["dismissal_rate"] or 0) > (bat_profile["pressure"]["baseline_dismissal_rate"] or 0) * 1.4:
            vs_bat.append("Cut off singles and string dots together: dismissal risk climbs after a run of dots.")
        mix = bat_profile["scoring_mix"]
        if (mix.get("boundary_run_share") or 0) >= 60:
            vs_bat.append(f"Protect the boundary: {mix['boundary_run_share']:.0f}% of runs come in fours and sixes.")
        elif (mix.get("rotation_percentage") or 0) >= 35:
            vs_bat.append(f"Field in the ring to stop rotation — {mix['rotation_percentage']:.0f}% of balls go for 1s, 2s or 3s.")
    use_bowl: List[str] = []
    if bowl_profile and bowl_profile["totals"]["legal_balls"] >= 120:
        ph = [p for p in bowl_profile["phases"] if p["legal_balls"] >= 60 and p["economy"]]
        if ph:
            best = min(ph, key=lambda p: p["economy"])
            threat = min((p for p in ph if p["strike_rate"]), key=lambda p: p["strike_rate"], default=None)
            use_bowl.append(f"Most economical in the {best['phase']} ({best['economy']:.2f} RPO).")
            if threat and threat is not best:
                use_bowl.append(f"Most dangerous in the {threat['phase']} (wicket every {threat['strike_rate']:.0f} balls).")
        sp = [r for r in bowl_profile["spells"]["by_position"] if r["legal_balls"] >= 60 and r["economy"]]
        if len(sp) >= 2 and all(r.get("phase_adjusted_economy_delta") is not None for r in sp):
            best = min(sp, key=lambda r: r["phase_adjusted_economy_delta"])
            use_bowl.append(f"Sharpest in the {best['position'].lower()} ({best['phase_adjusted_economy_delta']:+.2f} RPO vs own phase average); typical spell {bowl_profile['spells']['average_length'] or '—'} overs.")
        elif len(sp) >= 2:
            best = min(sp, key=lambda r: r["economy"])
            use_bowl.append(f"Most economical in the {best['position'].lower()} ({best['economy']:.2f} RPO); typical spell {bowl_profile['spells']['average_length'] or '—'} overs.")
    return {"bowling_to_batter": vs_bat, "using_bowler": use_bowl}
