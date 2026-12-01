"""Compose the weekly Freight Dashboard email body (takeaways + quality health + actions).

Every number is computed from this run's handoff-kit output
(_pipeline/_work/master_clean.pkl, quality log, Est Sysdate health), so the
email always matches the attached workbook and the portal / Teams publish.

Monday policy (Ivan 2026-12-01): run health checks and **report them in the email**,
then send. Only a true source-integrity STOP (duplicate/bad source) blocks send.

Usage:
    python compose_dashboard_email.py <kit_root> [out.html]
    python compose_dashboard_email.py <kit_root> --verify    exit 3 if not safe to email

Env:
    FREIGHT_SHIP_CAP              last ship date in the build (YYYY-MM-DD); default = max Ship Date
    FREIGHT_DASHBOARD_EMAIL_INTRO opening line (default matches Ivan's 10/5/26 send)
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

SHIP_TYPE_LABELS = {
    "INTERNAL FREIGHT": "internal",
    "3rd Party Freight": "3rd-party",
    "CPU": "CPU",
}


def _esc(s: str) -> str:
    return html.escape((s or "").strip())


def _money(v: float) -> str:
    sign = "-" if v < 0 else ""
    v = abs(v)
    if v >= 1_000_000:
        return f"{sign}${v / 1_000_000:.2f}M"
    if v >= 10_000:
        return f"{sign}${v / 1_000:.0f}K"
    return f"{sign}${v:,.0f}"


def _md(d: date) -> str:
    return f"{d.month}/{d.day}"


def _week_window(cap: date) -> tuple[date, date]:
    return cap - timedelta(days=cap.weekday()), cap


def _loads_by_type(w: pd.DataFrame) -> dict[str, int]:
    if w.empty:
        return {}
    per_load = w.groupby("Tracking #")["Ship Type"].agg(lambda s: s.mode().iat[0])
    return per_load.value_counts().to_dict()


def _uncosted_internal(w: pd.DataFrame) -> pd.Series:
    internal = w[w["Ship Type"] == "INTERNAL FREIGHT"]
    if internal.empty:
        return pd.Series(dtype=int)
    per_load = internal.groupby("Tracking #").agg(cost=("Frt Cost", "sum"), site=("Site", "first"))
    return per_load[per_load["cost"] == 0]["site"].value_counts()


def _fmt_types(counts: dict[str, int]) -> str:
    parts = [f"{counts[k]} {label}" for k, label in SHIP_TYPE_LABELS.items() if counts.get(k)]
    other = sum(v for k, v in counts.items() if k not in SHIP_TYPE_LABELS)
    if other:
        parts.append(f"{other} other")
    return ", ".join(parts)


def _n_loads(n: int) -> str:
    return f"{n} internal load{'' if n == 1 else 's'}"


def _fmt_sites(s: pd.Series) -> str:
    return ", ".join(f"{site} {n}" for site, n in s.items())


def _quality_diff(kit: Path) -> tuple[int, int] | None:
    qpath = kit / "_pipeline" / "_quality_log" / "quality_summary_latest.txt"
    if not qpath.is_file():
        return None
    qtxt = qpath.read_text(encoding="utf-8", errors="replace")
    m = re.search(
        r"DATA QUALITY DIFF — 2026.*?Newly excluded this run:\s+(\d+).*?Re-included this run[^:]*:\s+(\d+)",
        qtxt,
        re.S,
    )
    return (int(m.group(1)), int(m.group(2))) if m else None


def _latest_raw_vs_raw(qlog: Path) -> Path | None:
    cands = sorted(qlog.glob("raw_vs_raw_*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def _health_checks(
    kit: Path,
    *,
    cap: date,
    start: date,
    end: date,
    wk: pd.DataFrame,
    ship_max: date | None,
) -> list[str]:
    """Build Data quality / health lines for the email (send still proceeds)."""
    health: list[str] = []
    qlog = kit / "_pipeline" / "_quality_log"

    if qlog.joinpath("source_integrity_STOP.txt").is_file():
        health.append(
            "Issue — the source file looks duplicated or badly formed. "
            "Do not use these YTD numbers until we get a clean export."
        )

    # Week coverage (report, do not block send)
    if wk.empty:
        health.append(
            f"Heads-up — no shipments in the week ending {_md(end)}. "
            f"Confirm the Load Board was refreshed."
        )
    elif ship_max is not None:
        min_needed = end - timedelta(days=2)
        if ship_max < min_needed:
            health.append(
                f"Heads-up — data only runs through {ship_max.month}/{ship_max.day} "
                f"(short week vs a normal Friday close)."
            )
        else:
            health.append(
                f"Ship dates look complete through {ship_max.month}/{ship_max.day}."
            )

    # Est Sysdate / rate refresh (plain language for Justin / Juanita / Jim)
    health_json = qlog / "est_sysdate_health.json"
    if health_json.is_file():
        try:
            h = json.loads(health_json.read_text(encoding="utf-8"))
            db = float(h.get("delta_before") or 0)
            da = float(h.get("delta_after") or 0)
            frozen = int(h.get("auto_frozen") or 0)
            disc = h.get("discover") or {}
            appended = int(disc.get("appended") or 0)
            manual = int(disc.get("needs_manual") or 0)
            if abs(db) >= 500_000:
                health.append(
                    f"Heads-up — retail freight recovery estimates on already-shipped orders "
                    f"moved {_money(db)} vs last week’s file (usually a rate-card refresh). "
                    f"We auto-corrected where we could; remaining move after fixes {_money(da)}."
                )
                if frozen or appended:
                    health.append(
                        "Auto-fix applied prior-week estimates on the affected orders "
                        "so this week’s YTD is not inflated by placeholder quote rates."
                    )
            else:
                health.append(
                    "Retail recovery estimates vs last week look stable "
                    f"({_money(db)} net change on shared orders)."
                )
            if manual:
                health.append(
                    f"Heads-up — {manual} new order(s) hit lanes that use quote-placeholder "
                    f"rates and have no prior estimate to fall back on. Flagged for follow-up; "
                    f"Monday file still sent."
                )
        except Exception:
            health.append("Heads-up — could not read this week’s recovery health summary.")
    elif qlog.joinpath("est_sysdate_restatement_WARN.txt").is_file():
        health.append(
            "Heads-up — recovery estimates were restated vs last week; "
            "auto-corrections should already be in this file."
        )

    q = _quality_diff(kit)
    if q:
        excl, reinc = q
        if excl or reinc:
            health.append(
                f"Data cleanup — {excl} load(s) newly excluded, {reinc} brought back this run."
            )
            if excl >= 25:
                health.append(
                    f"Heads-up — {excl} loads newly excluded; worth a quick Data Quality look."
                )
        else:
            health.append("Data cleanup — no loads newly excluded or brought back this run.")

    if not any(
        x.startswith(("Issue", "Heads-up")) for x in health
    ):
        health.append("No data-quality issues flagged for this send.")

    return health


def compose(kit: Path) -> tuple[list[str], list[str], list[str], str]:
    takeaways: list[str] = []
    actions: list[str] = []

    pkl = kit / "_pipeline" / "_work" / "master_clean.pkl"
    df = pd.read_pickle(pkl)
    df["Ship Date"] = pd.to_datetime(df["Ship Date"]).dt.date

    cap_env = (os.environ.get("FREIGHT_SHIP_CAP") or "").strip()
    cap = date.fromisoformat(cap_env) if cap_env else df["Ship Date"].max()
    start, end = _week_window(cap)
    prev_start, prev_end = start - timedelta(days=7), end - timedelta(days=7)
    window = f"{_md(start)}–{_md(end)}"

    wk = df[(df["Ship Date"] >= start) & (df["Ship Date"] <= end)]
    prev = df[(df["Ship Date"] >= prev_start) & (df["Ship Date"] <= prev_end)]
    ytd = df[df["Ship Date"] <= end]
    ship_max = df["Ship Date"].max()

    takeaways.append(
        f"Data runs through Friday {cap.month}/{cap.day}/{cap:%y}: {len(ytd):,} rows "
        f"({ytd['Tracking #'].nunique():,} loads) YTD."
    )

    if wk.empty:
        actions.append(
            f"No ship dates in the new week ({window}) — confirm Juanita's Load Board was refreshed."
        )
    else:
        types = _loads_by_type(wk)
        n_loads = sum(types.values())
        prev_loads = prev["Tracking #"].nunique()
        delta = ""
        if prev_loads:
            diff = n_loads - prev_loads
            delta = f" ({'+' if diff >= 0 else ''}{diff} vs {_md(prev_start)}–{_md(prev_end)})"
        takeaways.append(
            f"New week {window}: {n_loads} loads{delta} — {_fmt_types(types)}; {len(wk):,} rows."
        )

        rev, rec, cost = wk["Revenue"].sum(), wk["Frt Recovery (Mixed)"].sum(), wk["Frt Cost"].sum()
        net = wk["Net Recovery"].sum()
        pct = f" ({rec / cost:.0%} recovered)" if cost else ""
        takeaways.append(
            f"Week {window}: {_money(rev)} revenue, {_money(rec)} freight recovery vs "
            f"{_money(cost)} freight cost{pct}; net {_money(net)}."
        )

        by_region = wk.groupby("Region")["Net Recovery"].sum().sort_values()
        worst = by_region[by_region < 0]
        if not worst.empty:
            region, val = worst.index[0], worst.iloc[0]
            takeaways.append(f"Largest net freight gap this week: {region} at {_money(val)}.")

        unc = _uncosted_internal(wk)
        if unc.sum():
            actions.append(
                f"{_n_loads(int(unc.sum()))} in {window} "
                f"{'has' if int(unc.sum()) == 1 else 'have'} no freight cost yet "
                f"({_fmt_sites(unc)}). Week totals will move once costs post."
            )

    y_rec, y_cost, y_net = ytd["Frt Recovery (Mixed)"].sum(), ytd["Frt Cost"].sum(), ytd["Net Recovery"].sum()
    y_pct = f" ({y_rec / y_cost:.0%})" if y_cost else ""
    takeaways.append(
        f"YTD 2026: {_money(ytd['Revenue'].sum())} revenue, {_money(y_rec)} recovered of "
        f"{_money(y_cost)} freight cost{y_pct}; net {_money(y_net)}."
    )

    if not prev.empty:
        prev_unc = _uncosted_internal(prev)
        if prev_unc.sum():
            actions.append(
                f"{_n_loads(int(prev_unc.sum()))} from {_md(prev_start)}–{_md(prev_end)} "
                f"{'is' if int(prev_unc.sum()) == 1 else 'are'} still uncosted "
                f"({_fmt_sites(prev_unc)})."
            )

    health = _health_checks(
        kit, cap=cap, start=start, end=end, wk=wk, ship_max=ship_max
    )

    q = _quality_diff(kit)
    if q:
        excl, reinc = q
        takeaways.append(
            f"Quality filter: {excl} loads newly excluded, {reinc} re-included this run."
        )

    qlog = kit / "_pipeline" / "_quality_log"
    if qlog.joinpath("source_integrity_STOP.txt").is_file():
        actions.insert(
            0,
            "Source file failed the integrity check — wait for a clean export before using YTD.",
        )
    if qlog.joinpath("new_placeholder_orders_WARN.txt").is_file():
        actions.append(
            "A few new orders are on quote-placeholder lanes with no prior estimate — "
            "we’ll update those once real rates are set."
        )

    if not actions:
        actions.append("No open data issues this week.")

    return takeaways[:8], health[:10], actions[:8], window


def verify_ready(kit: Path) -> list[str]:
    """Hard blockers only — health WARN/OK lines go in the email, not here."""
    problems: list[str] = []
    qlog = kit / "_pipeline" / "_quality_log"
    stop = qlog / "source_integrity_STOP.txt"
    if stop.is_file():
        problems.append("source-integrity gate fired (source_integrity_STOP.txt)")
    pkl = kit / "_pipeline" / "_work" / "master_clean.pkl"
    if not pkl.is_file():
        return problems + ["master_clean.pkl missing (kit build did not finish)"]
    return problems


def to_html(
    takeaways: list[str],
    health: list[str],
    actions: list[str],
    window: str,
) -> str:
    del window  # kept for call-site compatibility / future subject lines
    intro = (
        os.environ.get("FREIGHT_DASHBOARD_EMAIL_INTRO")
        or "Attached has been updated and I got the below comments."
    ).strip()
    t = "\n".join(f"<li>{_esc(x)}</li>" for x in takeaways)
    h = "\n".join(f"<li>{_esc(x)}</li>" for x in health)
    a = "\n".join(f"<li>{_esc(x)}</li>" for x in actions)
    return (
        f"<p>{_esc(intro)}</p>\n"
        "<p><b>Key takeaways</b></p>\n"
        f"<ul>\n{t}\n</ul>\n"
        "<p><b>Data check</b></p>\n"
        f"<ul>\n{h}\n</ul>\n"
        "<p><b>Action items</b></p>\n"
        f"<ul>\n{a}\n</ul>\n"
    )


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    kit = Path(sys.argv[1])
    if len(sys.argv) > 2 and sys.argv[2] == "--verify":
        problems = verify_ready(kit)
        for p in problems:
            print(f"NOT READY: {p}", file=sys.stderr)
        if not problems:
            print("READY")
        return 3 if problems else 0
    out = (
        Path(sys.argv[2])
        if len(sys.argv) > 2
        else kit / "_pipeline" / "_work" / "dashboard_email_body.html"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    takeaways, health, actions, window = compose(kit)
    out.write_text(to_html(takeaways, health, actions, window), encoding="utf-8")
    print(str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
