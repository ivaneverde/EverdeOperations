"""Meredith placeholder-rate overrides + weekly Est Sysdate health (Jonathan 2026-11-30).

1) Apply Order # overrides (pre-load Est) onto Est. Line Charges Sysdate + Frt Rec (No OE).
2) Raw-vs-raw reconcile vs prior archived YTD; write a quality-log report every run.
3) Auto-append / auto-freeze shared Retail movers to prior-week Est so Monday self-heals.
4) Brand-new placeholder-lane orders with no prior Est → WARN only (do not invent rates).
5) Ivan 2026-12-01: never block Monday email on Est WARN — auto-correct and send.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pandas as pd

OVERRIDE_NAME = "est_sysdate_overrides.csv"
DEFAULT_RESTATE_THRESHOLD = 500_000.0
# New order on a placeholder lane looks like Meredith's quote force: big round Est, tiny/no Line Charges.
PLACEHOLDER_MIN_EST = 2_000.0
PLACEHOLDER_MIN_RATIO = 8.0  # Est / max(Line Charges, 1)
PLACEHOLDER_MIN_DELTA_VS_PRIOR = 1_500.0


def overrides_csv_path(pipeline_dir: str | Path | None = None) -> Path | None:
    env = (os.environ.get("FREIGHT_EST_OVERRIDE_CSV") or "").strip()
    if env and Path(env).is_file():
        return Path(env)
    if pipeline_dir is None:
        pipeline_dir = Path(__file__).resolve().parents[1]
    p = Path(pipeline_dir) / "overrides" / OVERRIDE_NAME
    return p if p.is_file() else None


def load_overrides(csv_path: Path) -> pd.DataFrame:
    ov = pd.read_csv(csv_path)
    if "Order #" not in ov.columns or "override_est" not in ov.columns:
        raise SystemExit(f"Override CSV missing Order # / override_est: {csv_path}")
    ov["Order #"] = pd.to_numeric(ov["Order #"], errors="coerce")
    ov["override_est"] = pd.to_numeric(ov["override_est"], errors="coerce")
    ov = ov.dropna(subset=["Order #", "override_est"])
    return ov.drop_duplicates(subset=["Order #"], keep="first")


def _norm_order(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def lane_key(farm, ring) -> str:
    return f"{str(farm).strip()} -> {str(ring).strip()}"


def apply_order_overrides(
    df: pd.DataFrame,
    overrides: pd.DataFrame,
    *,
    order_col: str = "Order #",
    est_col: str = "Est. Line Charges Sysdate",
    frt_rec_col: str = "Frt Rec (No OE changes)",
) -> tuple[pd.DataFrame, dict]:
    """Scale est_col + frt_rec_col so each matched order totals override_est."""
    out = df.copy()
    if order_col not in out.columns:
        raise SystemExit(f"apply_order_overrides: missing {order_col}")
    for col in (est_col, frt_rec_col):
        if col not in out.columns:
            raise SystemExit(f"apply_order_overrides: missing {col}")
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0.0)

    orders = _norm_order(out[order_col])
    stats = {
        "orders_in_list": int(len(overrides)),
        "orders_matched": 0,
        "orders_missing": 0,
        "rows_touched": 0,
        "est_before": 0.0,
        "est_after": 0.0,
    }
    missing = []
    for _, row in overrides.iterrows():
        oid = float(row["Order #"])
        target = float(row["override_est"])
        mask = orders == oid
        n = int(mask.sum())
        if n == 0:
            stats["orders_missing"] += 1
            missing.append(int(oid) if oid == int(oid) else oid)
            continue
        stats["orders_matched"] += 1
        stats["rows_touched"] += n
        before = float(out.loc[mask, est_col].sum())
        stats["est_before"] += before
        for col in (est_col, frt_rec_col):
            cur = float(out.loc[mask, col].sum())
            idxs = out.index[mask]
            if abs(cur) < 1e-9:
                out.loc[idxs[0], col] = target
                if n > 1:
                    out.loc[idxs[1:], col] = 0.0
            else:
                out.loc[mask, col] = out.loc[mask, col] * (target / cur)
        stats["est_after"] += float(out.loc[mask, est_col].sum())

    stats["missing_order_ids"] = missing[:25]
    stats["est_delta"] = stats["est_after"] - stats["est_before"]
    return out, stats


def find_prior_ytd_xlsb(kit_root: Path, current_name: str | None = None) -> Path | None:
    arch = kit_root / "archive" / "data"
    cands = []
    for folder in (arch, kit_root):
        if not folder.is_dir():
            continue
        for p in folder.glob("Everde Freight Data YTD*.xlsb"):
            if p.name.startswith("~$"):
                continue
            if current_name and p.name == current_name:
                continue
            cands.append(p)
    if not cands:
        return None
    return sorted(cands, key=lambda p: p.stat().st_mtime, reverse=True)[0]


def load_raw_xlsb(path: Path) -> pd.DataFrame:
    from pyxlsb import open_workbook

    with open_workbook(str(path)) as wb:
        sheet = "Raw Data" if "Raw Data" in wb.sheets else wb.sheets[0]
        with wb.get_sheet(sheet) as sh:
            rows = [[c.v for c in row] for row in sh.rows()]
    header, seen = [], {}
    for i, x in enumerate(rows[0]):
        name = str(x).strip() if x is not None else f"c{i}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 0
        header.append(name)
    return pd.DataFrame(rows[1:], columns=header)


def _prep_money(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "Order #" in out.columns:
        out["Order #"] = _norm_order(out["Order #"])
    for c in (
        "Est. Line Charges Sysdate",
        "Line Charges",
        "OE Header Charges",
        "Frt Rec (No OE changes)",
        "Frt Cost",
        "Order Subtotal ",
        "Order Subtotal",
    ):
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce").fillna(0.0)
    if "Shipping Farm" in out.columns and "SO freight Ring" in out.columns:
        out["lane"] = [
            lane_key(f, r) for f, r in zip(out["Shipping Farm"], out["SO freight Ring"])
        ]
    return out


def retail_est_by_order_from_xlsb(path: Path) -> pd.Series:
    df = _prep_money(load_raw_xlsb(path))
    if "CUSTOMER TYPE" not in df.columns or "Order #" not in df.columns:
        return pd.Series(dtype=float)
    if "Est. Line Charges Sysdate" not in df.columns:
        return pd.Series(dtype=float)
    retail = df[df["CUSTOMER TYPE"].astype(str) == "Retail"]
    return retail.groupby("Order #")["Est. Line Charges Sysdate"].sum()


def retail_est_by_order_from_df(df: pd.DataFrame) -> pd.Series:
    d = _prep_money(df)
    if "CUSTOMER TYPE" not in d.columns:
        return pd.Series(dtype=float)
    retail = d[d["CUSTOMER TYPE"].astype(str) == "Retail"]
    return retail.groupby("Order #")["Est. Line Charges Sysdate"].sum()


def restatement_delta(
    df_new: pd.DataFrame,
    prior_by_order: pd.Series,
    *,
    order_col: str = "Order #",
    est_col: str = "Est. Line Charges Sysdate",
    cust_col: str = "CUSTOMER TYPE",
) -> tuple[float, int]:
    if prior_by_order.empty or cust_col not in df_new.columns:
        return 0.0, 0
    retail = df_new[df_new[cust_col].astype(str) == "Retail"].copy()
    retail[order_col] = _norm_order(retail[order_col])
    retail[est_col] = pd.to_numeric(retail[est_col], errors="coerce").fillna(0.0)
    new_by = retail.groupby(order_col)[est_col].sum()
    shared = new_by.index.intersection(prior_by_order.index)
    if len(shared) == 0:
        return 0.0, 0
    delta = float((new_by.loc[shared] - prior_by_order.loc[shared]).sum())
    return delta, int(len(shared))


def write_raw_vs_raw_report(
    df_new: pd.DataFrame,
    prior_path: Path,
    report_path: Path,
) -> dict:
    """Compare money columns on shared Retail Order #s; always write a report."""
    prior = _prep_money(load_raw_xlsb(prior_path))
    new = _prep_money(df_new)
    cols = [
        c
        for c in (
            "Est. Line Charges Sysdate",
            "Line Charges",
            "OE Header Charges",
            "Frt Cost",
            "Order Subtotal ",
            "Order Subtotal",
        )
        if c in new.columns and c in prior.columns
    ]
    new_r = new[new.get("CUSTOMER TYPE", pd.Series(dtype=str)).astype(str) == "Retail"]
    prior_r = prior[prior.get("CUSTOMER TYPE", pd.Series(dtype=str)).astype(str) == "Retail"]
    new_g = new_r.groupby("Order #")[cols].sum()
    prior_g = prior_r.groupby("Order #")[cols].sum()
    shared = new_g.index.intersection(prior_g.index)
    lines = [
        "RAW-VS-RAW RECONCILE (Retail Order # shared with prior YTD)",
        f"prior : {prior_path.name}",
        f"shared Retail orders: {len(shared):,}",
        f"report date: {date.today().isoformat()}",
        "",
    ]
    summary = {"shared_orders": int(len(shared)), "deltas": {}}
    if len(shared) == 0:
        lines.append("No shared Retail orders — nothing to reconcile.")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return summary

    for c in cols:
        d = float((new_g.loc[shared, c] - prior_g.loc[shared, c]).sum())
        summary["deltas"][c] = d
        lines.append(f"  {c}: {d:+,.2f}")

    # Top Est movers
    if "Est. Line Charges Sysdate" in cols:
        est_d = (new_g.loc[shared, "Est. Line Charges Sysdate"] - prior_g.loc[shared, "Est. Line Charges Sysdate"]).sort_values(
            ascending=False
        )
        lines += ["", "Top 15 Retail Order # Est. Line Charges Sysdate increases:"]
        for oid, val in est_d.head(15).items():
            if val <= 0:
                break
            lane = ""
            if "lane" in new_r.columns:
                sample = new_r.loc[new_r["Order #"] == oid, "lane"]
                if len(sample):
                    lane = f"  [{sample.iloc[0]}]"
            lines.append(f"  {int(oid) if float(oid)==int(oid) else oid}: {val:+,.0f}{lane}")

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def placeholder_lanes_from_overrides(overrides: pd.DataFrame) -> set[str]:
    if "lane" not in overrides.columns:
        return set()
    return {str(x).strip() for x in overrides["lane"].dropna().unique()}


def _looks_like_placeholder(est: float, line: float) -> bool:
    if est < PLACEHOLDER_MIN_EST:
        return False
    if line <= 0:
        return True
    return (est / max(line, 1.0)) >= PLACEHOLDER_MIN_RATIO


def discover_and_append_placeholder_orders(
    df_new: pd.DataFrame,
    prior_path: Path | None,
    csv_path: Path,
    *,
    quality_log: Path,
) -> dict:
    """Append new Retail placeholder-lane orders that exist in prior with a lower Est.

    Brand-new orders (no prior Est) on those lanes with placeholder-looking Est write
    new_placeholder_orders_STOP.txt and are counted in needs_manual — caller should STOP.
    """
    ov = load_overrides(csv_path)
    lanes = placeholder_lanes_from_overrides(ov)
    known = set(_norm_order(ov["Order #"]).dropna().tolist())
    new = _prep_money(df_new)
    if "lane" not in new.columns or "CUSTOMER TYPE" not in new.columns:
        return {"appended": 0, "needs_manual": 0, "manual_orders": []}

    retail = new[new["CUSTOMER TYPE"].astype(str) == "Retail"].copy()
    retail = retail[retail["lane"].isin(lanes)]
    if retail.empty:
        return {"appended": 0, "needs_manual": 0, "manual_orders": []}

    agg_map = {
        "est": ("Est. Line Charges Sysdate", "sum"),
        "line": ("Line Charges", "sum"),
        "lane": ("lane", "first"),
    }
    if "Customer Name" in retail.columns:
        agg_map["Customer"] = ("Customer Name", "first")
    agg = retail.groupby("Order #", as_index=False).agg(**agg_map)
    if "Customer" not in agg.columns:
        agg["Customer"] = ""
    prior_by = (
        retail_est_by_order_from_xlsb(prior_path) if prior_path is not None else pd.Series(dtype=float)
    )

    to_append = []
    needs_manual = []
    for _, row in agg.iterrows():
        oid = float(row["Order #"])
        if pd.isna(oid) or oid in known:
            continue
        est = float(row["est"])
        line = float(row["line"])
        if not _looks_like_placeholder(est, line):
            continue
        if oid in prior_by.index:
            prior_est = float(prior_by.loc[oid])
            if est - prior_est < PLACEHOLDER_MIN_DELTA_VS_PRIOR:
                continue
            # Prior already had a high estimate — still override to prior (freeze)
            override_est = prior_est
            to_append.append(
                {
                    "Order #": int(oid) if oid == int(oid) else oid,
                    "lane": row["lane"],
                    "Customer": row.get("Customer", ""),
                    "override_est": round(override_est, 2),
                    "est_sysdate_11_30": round(est, 2),
                    "placeholder_amt_1123": "",
                    "basis": "auto-appended from prior YTD Est (placeholder lane)",
                    "reason": (
                        "New Retail order on Meredith placeholder lane; "
                        "override = prior-week Est. Line Charges Sysdate"
                    ),
                }
            )
        else:
            needs_manual.append(
                {
                    "Order #": int(oid) if oid == int(oid) else oid,
                    "lane": row["lane"],
                    "Customer": row.get("Customer", ""),
                    "est": round(est, 2),
                    "line": round(line, 2),
                }
            )

    appended = 0
    if to_append:
        add = pd.DataFrame(to_append)
        # Preserve existing CSV columns order when possible
        cols = list(ov.columns)
        for c in add.columns:
            if c not in cols:
                cols.append(c)
        merged = pd.concat([ov, add], ignore_index=True, sort=False)
        merged = merged.drop_duplicates(subset=["Order #"], keep="first")
        merged.to_csv(csv_path, index=False)
        appended = len(add)
        # Mirror into repo copy if present
        repo_mirror = Path(
            r"C:\Users\isunderland\everde-ai-operations\scripts\freight\overrides"
        ) / OVERRIDE_NAME
        if repo_mirror.parent.is_dir():
            try:
                merged.to_csv(repo_mirror, index=False)
            except Exception:
                pass

    # WARN only — Monday email must still go out. Flag for follow-up; do not invent rates.
    warn_path = quality_log / "new_placeholder_orders_WARN.txt"
    legacy_stop = quality_log / "new_placeholder_orders_STOP.txt"
    if legacy_stop.is_file():
        legacy_stop.unlink()
    if needs_manual:
        lines = [
            "NEW PLACEHOLDER-LANE ORDERS — WARNING (email still sends)",
            "These Retail orders are on Meredith placeholder lanes, look like quote-force",
            "rates, and have NO prior-week Est to restore. Review / add override_est to",
            f"{csv_path.name} when real rates are known. Monday publish continues.",
            "",
        ]
        for m in needs_manual:
            lines.append(
                f"  Order {m['Order #']}: {m['lane']}  Est={m['est']:,.0f}  "
                f"LineCharges={m['line']:,.0f}  {m['Customer']}"
            )
        quality_log.mkdir(parents=True, exist_ok=True)
        warn_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    elif warn_path.is_file():
        warn_path.unlink()

    return {
        "appended": appended,
        "needs_manual": len(needs_manual),
        "manual_orders": needs_manual[:50],
        "lanes_watched": sorted(lanes),
    }


def auto_freeze_shared_movers_to_prior(
    df: pd.DataFrame,
    prior_by: pd.Series,
    csv_path: Path,
    *,
    min_delta: float = PLACEHOLDER_MIN_DELTA_VS_PRIOR,
) -> int:
    """Append shared Retail Order #s whose Est jumped vs prior; override = prior Est.

    Keeps Monday unattended: if the CSV is missing movers, grow it from prior YTD
    instead of blocking the email.
    """
    if prior_by.empty or "CUSTOMER TYPE" not in df.columns:
        return 0
    new_by = retail_est_by_order_from_df(df)
    shared = new_by.index.intersection(prior_by.index)
    if len(shared) == 0:
        return 0
    ov = load_overrides(csv_path) if csv_path.is_file() else pd.DataFrame(columns=["Order #", "override_est"])
    known = set(_norm_order(ov["Order #"]).dropna().tolist()) if len(ov) else set()
    d = _prep_money(df)
    retail = d[d["CUSTOMER TYPE"].astype(str) == "Retail"]
    lane_by = (
        retail.groupby("Order #")["lane"].first()
        if "lane" in retail.columns
        else pd.Series(dtype=object)
    )
    cust_by = (
        retail.groupby("Order #")["Customer Name"].first()
        if "Customer Name" in retail.columns
        else pd.Series(dtype=object)
    )
    rows = []
    for oid in shared:
        delta = float(new_by.loc[oid] - prior_by.loc[oid])
        if delta < min_delta:
            continue
        if oid in known:
            continue
        rows.append(
            {
                "Order #": int(oid) if float(oid) == int(oid) else oid,
                "lane": lane_by.get(oid, "") if len(lane_by) else "",
                "Customer": cust_by.get(oid, "") if len(cust_by) else "",
                "override_est": round(float(prior_by.loc[oid]), 2),
                "est_sysdate_11_30": round(float(new_by.loc[oid]), 2),
                "placeholder_amt_1123": "",
                "basis": "auto-freeze shared mover to prior-week Est",
                "reason": (
                    "Retail Est. Line Charges Sysdate jumped vs prior YTD; "
                    "Monday auto-freeze to prior estimate so email can send"
                ),
            }
        )
    if not rows:
        return 0
    add = pd.DataFrame(rows)
    cols = list(ov.columns) if len(ov.columns) else list(add.columns)
    for c in add.columns:
        if c not in cols:
            cols.append(c)
    merged = pd.concat([ov, add], ignore_index=True, sort=False) if len(ov) else add
    merged = merged.drop_duplicates(subset=["Order #"], keep="first")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    merged.to_csv(csv_path, index=False)
    return len(add)


def run_weekly_est_health(
    df: pd.DataFrame,
    *,
    pipeline_dir: Path,
    kit_root: Path,
    current_source_name: str | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Reconcile, auto-append/freeze overrides, apply them — then continue (no email block).

    Ivan 2026-12-01: Monday must still send. Guards auto-correct + WARN; they do not
    SystemExit for Est Sysdate issues. True source-integrity STOP (dupes) stays separate.
    """
    quality_log = pipeline_dir / "_quality_log"
    quality_log.mkdir(parents=True, exist_ok=True)
    ov_path = overrides_csv_path(pipeline_dir)
    if ov_path is None:
        ov_path = pipeline_dir / "overrides" / OVERRIDE_NAME
    prior = find_prior_ytd_xlsb(kit_root, current_name=current_source_name)
    stats: dict = {"prior": prior.name if prior else None}

    if prior is not None:
        report = quality_log / f"raw_vs_raw_{date.today().isoformat()}.txt"
        try:
            stats["raw_vs_raw"] = write_raw_vs_raw_report(df, prior, report)
            stats["raw_vs_raw_report"] = str(report)
            print(f"  Raw-vs-raw report: {report}")
            for k, v in stats["raw_vs_raw"].get("deltas", {}).items():
                print(f"    {k}: {v:+,.0f}")
        except Exception as exc:
            print(f"  Raw-vs-raw report failed: {exc}")

    prior_by = retail_est_by_order_from_xlsb(prior) if prior is not None else pd.Series(dtype=float)
    delta_before, shared_n = restatement_delta(df, prior_by)
    stats["delta_before"] = delta_before
    stats["shared_n"] = shared_n
    print(
        f"  Est Sysdate restatement vs prior: {delta_before:+.0f} "
        f"on {shared_n:,} shared Retail orders"
    )

    discover = {"appended": 0, "needs_manual": 0}
    if ov_path is not None:
        # Ensure parent exists even if CSV not created yet
        ov_path.parent.mkdir(parents=True, exist_ok=True)
        if ov_path.is_file():
            discover = discover_and_append_placeholder_orders(
                df, prior, ov_path, quality_log=quality_log
            )
            stats["discover"] = discover
            if discover["appended"]:
                print(
                    f"  Auto-appended {discover['appended']} new placeholder-lane "
                    f"Order #s to {ov_path.name}"
                )
            if discover["needs_manual"]:
                print(
                    f"  WARNING: {discover['needs_manual']} new placeholder-lane orders "
                    f"have no prior Est — see new_placeholder_orders_WARN.txt (email continues)"
                )

        # If restatement is large, auto-freeze remaining shared movers to prior Est
        # so Monday does not depend on a human before send.
        if abs(delta_before) >= DEFAULT_RESTATE_THRESHOLD and not prior_by.empty:
            n_freeze = auto_freeze_shared_movers_to_prior(df, prior_by, ov_path)
            stats["auto_frozen"] = n_freeze
            if n_freeze:
                print(
                    f"  Auto-froze {n_freeze} shared Retail Order #s to prior-week Est "
                    f"(restatement self-heal for Monday send)"
                )

    applied = False
    delta_after = delta_before
    if ov_path is not None and ov_path.is_file():
        ov = load_overrides(ov_path)
        df, ov_stats = apply_order_overrides(df, ov)
        applied = True
        stats["override_apply"] = ov_stats
        print(
            f"  Applied Est Sysdate overrides: matched {ov_stats['orders_matched']}/"
            f"{ov_stats['orders_in_list']} orders, Est delta {ov_stats['est_delta']:+.0f}"
        )
        if ov_stats["orders_missing"]:
            print(
                f"  WARNING: {ov_stats['orders_missing']} override Order #s not in source "
                f"(sample): {ov_stats['missing_order_ids']}"
            )
        delta_after, _ = restatement_delta(df, prior_by)
        print(f"  Est Sysdate restatement after overrides: {delta_after:+.0f}")
    stats["delta_after"] = delta_after
    stats["overrides_applied"] = applied

    # WARN file for visibility — never block Monday email on Est restatement.
    warn = quality_log / "est_sysdate_restatement_WARN.txt"
    legacy_stop = quality_log / "est_sysdate_restatement_STOP.txt"
    if legacy_stop.is_file():
        legacy_stop.unlink()
    if abs(delta_before) >= DEFAULT_RESTATE_THRESHOLD:
        warn.write_text(
            "EST SYSDATE RESTATEMENT — WARNING (email still sends)\n"
            f"Retail Est. Line Charges Sysdate moved {delta_before:+.0f} vs prior "
            f"({shared_n:,} shared orders) before overrides; after apply {delta_after:+.0f}.\n"
            f"Prior: {prior.name if prior else '(none)'}\n"
            "Overrides auto-applied / auto-frozen where prior Est existed. "
            "Review raw_vs_raw report if the residual is still large.\n",
            encoding="utf-8",
        )
        print(
            f"  WARNING: Est Sysdate restatement {delta_before:+.0f} "
            f"(after overrides {delta_after:+.0f}) — logged; Monday continues"
        )
    elif warn.is_file():
        warn.unlink()

    # Compact summary for email compose
    (quality_log / "est_sysdate_health.json").write_text(
        __import__("json").dumps(
            {
                "delta_before": delta_before,
                "delta_after": delta_after,
                "shared_n": shared_n,
                "overrides_applied": applied,
                "discover": discover,
                "auto_frozen": stats.get("auto_frozen", 0),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return df, stats
