#!/usr/bin/env python3
"""
Build Juanita's Everde Freight Data YTD workbook from an Oracle Load Board dump.

Input (Oracle dump):  \\\\10.178.0.201\\OracleShare\\everde_prod\\freight_load_board_*.xls
                      or freight_load_board_*.xml (same BI Publisher HTML, different extension)
                      moved to DataDrops\\Freight\\WeeklyDrop\\archive, then converted.
Output: Juanita Load Board 2026 folder + DataDrops\\Freight\\WeeklyDrop

    Oracle columns paste into Raw Data C:AN. Columns A:B and AO:BP are Juanita's formulas.
Lookup Tab + Truck Capacity (EU fill rates) stay with the template copy, then pivots refresh.

Template pick: newest Everde Freight Data YTD *.xlsb on the 2026 Load Board folder.
Juanita 2026-10-19: prefer the book whose name includes "fill rate updated" so STE/BRA/WIN
EU rates on Truck Capacity carry forward. No extra Raw Data columns.

Usage:
    python scripts/freight/build_load_board.py --source "path.xlsx"
    python scripts/freight/build_load_board.py --from-archive
    python scripts/freight/build_load_board.py --from-archive --force
    python scripts/freight/build_load_board.py --validate-headers
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

XL_UP = -4162
XL_TO_LEFT = -4159
XL_CALC_MANUAL = -4135
XL_CALC_AUTOMATIC = -4105

ORACLE_HEADER_ROW = 12  # 0-based; row 13 in Excel
VALUE_FIRST_COL = 3  # C
VALUE_LAST_COL = 40  # AN
FORMULA_LEFT = ("A", "B")
FORMULA_RIGHT = ("AO", "BP")

DEFAULT_DATA_ROOT = r"\\192.168.190.10\Claude Sandbox\DataDrops"
DEFAULT_JUANITA_SHARE = (
    r"\\VRD-AWSECS\Everde Central Share\Farms\Performance Reports"
    r"\Freight Load Board Reports\Load Board Reports\2026"
)
DEFAULT_ORACLE_DROP = r"\\10.178.0.201\OracleShare\everde_prod"
# Juanita 2026-10-19: "created a new file and stated Fill rate updated"
DEFAULT_SUFFIX = "with MAR-26 Rates with updated 26 BUD YE COSTS-fill rate updated"
FILL_RATE_MARK = "fill rate updated"
YTD_STAMP_RE = re.compile(r"YTD\s+(\d{1,2})-(\d{1,2})-(\d{2})", re.I)
ORACLE_NAME_RE = re.compile(r"freight[_ ]?load[_ ]?board", re.I)
ORACLE_SUFFIXES = {".xlsx", ".xls", ".xml"}
STATE_NAME = "load-board-oracle.json"

# Raw Data columns for Meredith placeholder overrides (Jonathan 2026-11-30)
COL_ORDER = 4  # D Order #
COL_EST_SYSDATE = 20  # T Est. Line Charges Sysdate
COL_FRT_REC_NO_OE = 58  # BF Frt Rec (No OE changes)


def _est_override_csv() -> Path | None:
    """Prefer kit _pipeline/overrides, then repo scripts/freight/overrides."""
    import os

    env = (os.environ.get("FREIGHT_EST_OVERRIDE_CSV") or "").strip()
    if env and Path(env).is_file():
        return Path(env)
    kit = (os.environ.get("FREIGHT_HANDOFF_KIT") or r"C:\Users\isunderland\FreightHandoff").strip()
    cands = [
        Path(kit) / "_pipeline" / "overrides" / "est_sysdate_overrides.csv",
        Path(__file__).resolve().parent / "overrides" / "est_sysdate_overrides.csv",
    ]
    for p in cands:
        if p.is_file():
            return p
    return None


def apply_est_sysdate_overrides_excel(ws, last_data: int, csv_path: Path) -> int:
    """Replace Est Sysdate + Frt Rec No OE on listed Order #s (scale multi-row orders)."""
    ov = pd.read_csv(csv_path)
    ov["Order #"] = pd.to_numeric(ov["Order #"], errors="coerce")
    ov["override_est"] = pd.to_numeric(ov["override_est"], errors="coerce")
    ov = ov.dropna(subset=["Order #", "override_est"]).drop_duplicates(subset=["Order #"])
    targets = {float(r["Order #"]): float(r["override_est"]) for _, r in ov.iterrows()}
    if not targets or last_data < 2:
        return 0

    order_vals = ws.Range(ws.Cells(2, COL_ORDER), ws.Cells(last_data, COL_ORDER)).Value
    est_vals = ws.Range(ws.Cells(2, COL_EST_SYSDATE), ws.Cells(last_data, COL_EST_SYSDATE)).Value
    frt_vals = ws.Range(ws.Cells(2, COL_FRT_REC_NO_OE), ws.Cells(last_data, COL_FRT_REC_NO_OE)).Value

    def _col_to_list(block) -> list:
        if block is None:
            return []
        if not isinstance(block, tuple):
            return [block]
        # Single column: ((v,), (v,), ...) or flat for 1 cell
        out = []
        for item in block:
            if isinstance(item, tuple):
                out.append(item[0] if item else None)
            else:
                out.append(item)
        return out

    orders = _col_to_list(order_vals)
    est = _col_to_list(est_vals)
    frt = _col_to_list(frt_vals)
    n = min(len(orders), len(est), len(frt), last_data - 1)
    # index rows by order
    from collections import defaultdict

    by_order: dict[float, list[int]] = defaultdict(list)
    for i in range(n):
        try:
            oid = float(orders[i]) if orders[i] is not None else None
        except (TypeError, ValueError):
            oid = None
        if oid is not None and oid in targets:
            by_order[oid].append(i)

    matched = 0
    for oid, idxs in by_order.items():
        target = targets[oid]
        matched += 1
        cur_est = sum(float(est[i] or 0) for i in idxs)
        cur_frt = sum(float(frt[i] or 0) for i in idxs)
        for col_vals, cur in ((est, cur_est), (frt, cur_frt)):
            if abs(cur) < 1e-9:
                col_vals[idxs[0]] = target
                for i in idxs[1:]:
                    col_vals[i] = 0.0
            else:
                scale = target / cur
                for i in idxs:
                    col_vals[i] = float(col_vals[i] or 0) * scale

    # Write back only touched rows (value constants — formula broken on purpose for overrides)
    for oid, idxs in by_order.items():
        for i in idxs:
            r = 2 + i
            ws.Cells(r, COL_EST_SYSDATE).Value = est[i]
            ws.Cells(r, COL_FRT_REC_NO_OE).Value = frt[i]
    return matched


def data_root() -> Path:
    import os

    root = os.environ.get("PORTAL_DATA_ROOT") or DEFAULT_DATA_ROOT
    return Path(str(root).replace("/", "\\").rstrip("\\"))


def weekly_drop() -> Path:
    import os

    override = os.environ.get("FREIGHT_WEEKLY_DROP")
    if override:
        return Path(str(override).replace("/", "\\").rstrip("\\"))
    return data_root() / "Freight" / "WeeklyDrop"


def archive_dir() -> Path:
    import os

    override = os.environ.get("FREIGHT_LOAD_BOARD_ARCHIVE")
    if override:
        return Path(str(override).replace("/", "\\").rstrip("\\"))
    return weekly_drop() / "archive"


def oracle_live_dir() -> Path:
    import os

    override = os.environ.get("FREIGHT_ORACLE_DROP") or os.environ.get("FREIGHT_ORACLE_ARCHIVE")
    if override:
        return Path(str(override).replace("/", "\\").rstrip("\\"))
    return Path(DEFAULT_ORACLE_DROP)


def juanita_share() -> Path:
    import os

    override = os.environ.get("FREIGHT_SOURCE_DROP")
    if override:
        return Path(str(override).replace("/", "\\").rstrip("\\"))
    return Path(DEFAULT_JUANITA_SHARE)


def output_dir() -> Path:
    import os

    override = os.environ.get("FREIGHT_LOAD_BOARD_OUTPUT")
    if override:
        return Path(str(override).replace("/", "\\").rstrip("\\"))
    return juanita_share()


def state_path() -> Path:
    repo = Path(__file__).resolve().parents[2]
    return repo / ".everde-scheduler" / STATE_NAME


def log(msg: str) -> None:
    print(msg, flush=True)


DATE_HEADERS = {"Actual Ship Date", "Schedule Ship Date", "Load Date"}
EXCEL_ERR_NA = -2146826246


def to_com(v):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (ValueError, TypeError):
        pass
    if isinstance(v, pd.Timestamp):
        dt = v.to_pydatetime()
        return dt.replace(tzinfo=None) if dt.tzinfo else dt
    if isinstance(v, datetime):
        return v.replace(tzinfo=None) if v.tzinfo else v
    if isinstance(v, np.bool_):
        return bool(v)
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, np.floating):
        x = float(v)
        if np.isnan(x) or np.isinf(x):
            return None
        return x
    if isinstance(v, float) and (np.isnan(v) or np.isinf(v)):
        return None
    return v


def excel_date_serial(v):
    """Midnight Excel serial so VLOOKUP against Lookup Tab dates is an exact match."""
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (ValueError, TypeError):
        pass
    ts = pd.to_datetime(v, errors="coerce")
    if pd.isna(ts):
        return None
    origin = pd.Timestamp("1899-12-30")
    return int((ts.normalize() - origin) / pd.Timedelta(days=1))


def is_excel_error(v) -> bool:
    if isinstance(v, int) and v <= -2146820000:
        return True
    if isinstance(v, str) and v.startswith("#"):
        return True
    return False


def list_oracle_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return [
        p
        for p in folder.iterdir()
        if p.is_file()
        and p.suffix.lower() in ORACLE_SUFFIXES
        and ORACLE_NAME_RE.search(p.name)
        and not p.name.startswith("~$")
        and not p.name.startswith(".")
    ]


def find_newest_oracle(folder: Path) -> Path | None:
    files = list_oracle_files(folder)
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def find_newest_oracle_anywhere() -> Path | None:
    found: list[Path] = []
    for folder in (oracle_live_dir(), archive_dir()):
        p = find_newest_oracle(folder)
        if p:
            found.append(p)
    if not found:
        return None
    return max(found, key=lambda p: p.stat().st_mtime)


def copy_with_retry(src: Path, dest: Path, attempts: int = 8, delay: float = 3.0) -> None:
    """Copy to a share that Excel/OneDrive sometimes still has open (WinError 32)."""
    last: Exception | None = None
    dest.parent.mkdir(parents=True, exist_ok=True)
    for i in range(1, attempts + 1):
        try:
            shutil.copy2(src, dest)
            return
        except OSError as exc:
            last = exc
            winerr = getattr(exc, "winerror", None)
            if winerr not in (32, 5) and not isinstance(exc, PermissionError):
                raise
            log(f"Copy busy ({exc}); retry {i}/{attempts} in {delay:.0f}s -> {dest}")
            time.sleep(delay)
    raise last  # type: ignore[misc]


def unique_archive_path(src: Path, dest_dir: Path) -> Path:
    dest = dest_dir / src.name
    if not dest.exists():
        return dest
    try:
        if dest.stat().st_size == src.stat().st_size:
            return dest
    except OSError:
        pass
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return dest_dir / f"{src.stem}_{stamp}{src.suffix}"


def move_live_dumps_to_archive() -> list[Path]:
    """Move freight_load_board dumps off everde_prod into WeeklyDrop\\archive."""
    live = oracle_live_dir()
    dest_dir = archive_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    if not live.is_dir():
        log(f"Oracle live drop not reachable: {live}")
        return moved
    files = list_oracle_files(live)
    if not files:
        log(f"No freight_load_board dump in {live} (already clear).")
        return moved
    for src in files:
        dest = unique_archive_path(src, dest_dir)
        log(f"Moving {src} -> {dest}")
        try:
            if dest.exists() and dest.stat().st_size == src.stat().st_size:
                src.unlink()
                log(f"  already in archive; removed live copy")
                moved.append(dest)
                continue
            shutil.copy2(src, dest)
            src.unlink()
            moved.append(dest)
        except Exception as exc:
            log(f"  FAILED to clear live dump {src.name}: {exc}")
            if dest.exists():
                moved.append(dest)
    leftover = list_oracle_files(live)
    if leftover:
        log(f"WARNING: still on everde_prod: {[p.name for p in leftover]}")
    else:
        log("everde_prod freight dumps cleared.")
    return moved


def file_looks_like_html(path: Path) -> bool:
    with path.open("rb") as f:
        head = f.read(120).lstrip().lower()
    return (
        head.startswith(b"<html")
        or head.startswith(b"<?xml")
        or b"oracle bi publisher" in head
    )


def convert_oracle_to_xlsx(source: Path, dest_xlsx: Path) -> Path:
    """Oracle HTML-as-.xls (BI Publisher) -> real .xlsx so pandas can read it."""
    import win32com.client as win32

    excel = None
    wb = None
    try:
        excel = win32.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AskToUpdateLinks = False
        log(f"Excel-converting Oracle dump: {source.name}")
        wb = excel.Workbooks.Open(str(source), ReadOnly=True, UpdateLinks=0)
        if dest_xlsx.exists():
            dest_xlsx.unlink()
        wb.SaveAs(str(dest_xlsx), FileFormat=51)  # xlOpenXMLWorkbook
        wb.Close(SaveChanges=False)
        wb = None
        log(f"Converted xlsx size={dest_xlsx.stat().st_size:,} bytes")
        return dest_xlsx
    finally:
        if wb is not None:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass
        if excel is not None:
            try:
                excel.Quit()
            except Exception:
                pass


def prepare_oracle_for_pandas(source: Path) -> tuple[Path, Path | None]:
    """Return (path pandas should read, temp dir to delete or None)."""
    needs_convert = source.suffix.lower() != ".xlsx" or file_looks_like_html(source)
    if not needs_convert:
        return source, None
    work = Path(tempfile.mkdtemp(prefix="everde-oracle-src-"))
    # BI Publisher often saves HTML as .xls; Fila's 10/12 drop used .xml with the same HTML.
    # Excel's HTML importer is reliable on .xls, so rename .xml HTML locally before Open.
    local_name = source.name
    if source.suffix.lower() == ".xml":
        local_name = source.stem + ".xls"
        log(f"Oracle dump is .xml HTML; opening locally as {local_name}")
    local = work / local_name
    log(f"Copying Oracle dump locally ({source.stat().st_size:,} bytes)...")
    shutil.copy2(source, local)
    xlsx = work / f"{source.stem}.xlsx"
    convert_oracle_to_xlsx(local, xlsx)
    return xlsx, work


def template_sort_key(path: Path) -> tuple:
    """Latest YTD date in the filename, then Juanita's fill-rate book, then mtime.

    Same-week 10-19-26 convert vs 10-19-26-fill-rate-updated: fill-rate wins even if
    someone re-saves the older rates file. A later YTD stamp (next Monday's output)
    still wins so the chain of copied Truck Capacity rates continues.
    """
    m = YTD_STAMP_RE.search(path.name)
    if m:
        month, day, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        ytd = (2000 + yy, month, day)
    else:
        ytd = (0, 0, 0)
    fill = 1 if FILL_RATE_MARK in path.name.lower() else 0
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (ytd, fill, mtime)


def find_newest_template(folders: list[Path], exclude_names: set[str] | None = None) -> Path | None:
    found: list[Path] = []
    skip = {n.lower() for n in (exclude_names or set())}
    for folder in folders:
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            if not p.is_file():
                continue
            name = p.name
            if name.lower() in skip:
                continue
            if not name.lower().endswith(".xlsb"):
                continue
            if not name.startswith("Everde Freight Data"):
                continue
            if "CALIFORNIA" in name.upper():
                continue
            found.append(p)
    if not found:
        return None
    return max(found, key=template_sort_key)


def parse_as_of_from_oracle(path: Path) -> datetime:
    hdr = pd.read_excel(path, sheet_name=0, header=None, nrows=12)
    for i in range(len(hdr)):
        left = str(hdr.iloc[i, 0]).strip() if pd.notna(hdr.iloc[i, 0]) else ""
        if left.lower().startswith("actual ship date to"):
            raw = str(hdr.iloc[i, 1]).strip() if hdr.shape[1] > 1 and pd.notna(hdr.iloc[i, 1]) else ""
            raw = raw.lstrip(":").strip()
            for fmt in ("%d-%b-%y", "%d-%b-%Y", "%m/%d/%Y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(raw, fmt)
                except ValueError:
                    continue
    df = pd.read_excel(path, sheet_name=0, header=ORACLE_HEADER_ROW, usecols=["Actual Ship Date"])
    mx = pd.to_datetime(df["Actual Ship Date"], errors="coerce").max()
    if pd.isna(mx):
        raise SystemExit("Could not determine Actual Ship Date To from Oracle dump")
    return mx.to_pydatetime()


def generated_stamp(when: datetime | None = None) -> str:
    """File-name date: day the workbook was generated (e.g. 9-14-26)."""
    d = when or datetime.now()
    return f"{d.month}-{d.day}-{d:%y}"


def suffix_from_template(template: Path) -> str:
    m = re.search(r"\bwith\b.+$", template.stem, re.I)
    if m:
        return m.group(0).strip()
    return DEFAULT_SUFFIX


def output_name(template: Path, when: datetime | None = None) -> str:
    return f"Everde Freight Data YTD {generated_stamp(when)} {suffix_from_template(template)}.xlsb"


def load_oracle_values(path: Path) -> tuple[pd.DataFrame, list[str]]:
    df = pd.read_excel(path, sheet_name=0, header=ORACLE_HEADER_ROW)
    df = df.dropna(how="all")
    for col in df.columns:
        if str(col).strip() in DATE_HEADERS:
            df[col] = df[col].map(excel_date_serial)
    cols = [str(c) for c in df.columns]
    log(f"Oracle rows={len(df)} cols={len(cols)}")
    if len(df) < 10:
        raise SystemExit(f"Oracle dump looks empty: {path}")
    return df, cols


def validate_headers(oracle_cols: list[str], template_cols: list[str]) -> None:
    if len(oracle_cols) != len(template_cols):
        raise SystemExit(
            f"Column count mismatch: Oracle {len(oracle_cols)} vs template C:AN {len(template_cols)}"
        )
    mismatches = []
    for i, (a, b) in enumerate(zip(oracle_cols, template_cols)):
        if a.strip() != str(b).strip():
            mismatches.append(f"  col {i + 1}: oracle={a!r} template={b!r}")
    if mismatches:
        raise SystemExit("Raw Data C:AN headers do not match Oracle dump:\n" + "\n".join(mismatches))


def oracle_headers_from_html(path: Path) -> list[str] | None:
    """Pull Oracle column headers from a BI Publisher HTML dump without Excel."""
    if not path.is_file():
        return None
    try:
        if not file_looks_like_html(path):
            return None
    except OSError:
        return None
    with path.open("rb") as f:
        blob = f.read(1024 * 1024)
    text = blob.decode("utf-8", errors="replace")
    hit = re.search(r"<b>\s*Tracking\s*#\s*</b>", text, flags=re.I)
    if not hit:
        return None
    # Data table is the rest of the dump (no </table> in the first MB). Use this <tr> only.
    tr_start = text.rfind("<tr", 0, hit.start())
    tr_end = text.find("</tr>", hit.start())
    if tr_start < 0 or tr_end < 0:
        return None
    row = text[tr_start:tr_end]
    headers = [re.sub(r"\s+", " ", h).strip() for h in re.findall(r"<b>(.*?)</b>", row, flags=re.I | re.S)]
    return [h for h in headers if h] or None


def planned_output_names(when: datetime | None = None) -> set[str]:
    stamp = generated_stamp(when)
    return {
        f"Everde Freight Data YTD {stamp} {DEFAULT_SUFFIX}.xlsb",
        f"Everde Freight Data YTD {stamp} with MAR-26 Rates with updated 26 BUD YE COSTS.xlsb",
    }


def choose_template(args: argparse.Namespace, generated: datetime | None = None) -> Path:
    if args.template:
        template = Path(args.template)
    else:
        template = find_newest_template(
            [output_dir(), juanita_share(), weekly_drop()],
            exclude_names=planned_output_names(generated),
        )
    if template is None or not template.is_file():
        raise SystemExit("No Everde Freight Data*.xlsb template found in WeeklyDrop or Juanita share")
    return template


def inspect_template(template: Path) -> dict:
    """Read Raw Data C:AN headers, row-2 formulas, and BRA/STE/WIN Truck Capacity rates."""
    import win32com.client as win32

    excel = None
    wb = None
    try:
        excel = win32.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AskToUpdateLinks = False
        wb = excel.Workbooks.Open(str(template), ReadOnly=True, UpdateLinks=0)
        try:
            ws = wb.Worksheets("Raw Data")
        except Exception as exc:
            raise SystemExit(f"Template is missing 'Raw Data' tab: {exc}") from exc
        info: dict = {
            "headers": col_headers(ws, VALUE_FIRST_COL, VALUE_LAST_COL),
            "a2": ws.Range("A2").Formula,
            "b2": ws.Range("B2").Formula,
            "ao2": ws.Cells(2, 41).Formula,
            "last_col": last_used_col(ws),
            "last_row": last_used_row(ws),
            "fill_rates": [],
        }
        try:
            tc = wb.Worksheets("Truck Capacity")
        except Exception as exc:
            raise SystemExit(f"Template is missing 'Truck Capacity' tab: {exc}") from exc
        nr = int(tc.UsedRange.Rows.Count)
        for r in range(2, nr + 1):
            farm = tc.Cells(r, 2).Value
            if str(farm) in {"BRA", "STE", "WIN"}:
                info["fill_rates"].append((tc.Cells(r, 1).Value, tc.Cells(r, 5).Value))
        return info
    finally:
        if wb is not None:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass
        if excel is not None:
            try:
                excel.Quit()
            except Exception:
                pass


def validate_headers_cli(args: argparse.Namespace) -> int:
    """Smoke-check the chosen Juanita template (no paste / no Monday rebuild)."""
    template = choose_template(args)
    mark = " (fill rate updated)" if FILL_RATE_MARK in template.name.lower() else ""
    log(f"Template: {template}{mark}")
    info = inspect_template(template)
    headers = [str(h) if h is not None else "" for h in info["headers"]]
    log(f"Raw Data C:AN cols={len(headers)} last_col={info['last_col']} last_row={info['last_row']}")
    for i, h in enumerate(headers, start=VALUE_FIRST_COL):
        log(f"  col {i}: {h}")
    if not str(info["a2"]).startswith("=") or not str(info["ao2"]).startswith("="):
        raise SystemExit("Template row 2 is missing Juanita formulas on A:B / AO:BP")
    log(f"A2 {info['a2']}")
    log(f"AO2 {info['ao2']}")
    log("Truck Capacity BRA/STE/WIN (# of EU's not racked):")
    for key, eu in info["fill_rates"]:
        log(f"  {key}: {eu}")

    source = Path(args.source) if args.source else find_newest_oracle(archive_dir()) or find_newest_oracle_anywhere()
    if source is None:
        log("No Oracle dump in archive/live drop; skipped dump header compare.")
        return 0
    log(f"Oracle dump: {source}")
    oracle_cols = oracle_headers_from_html(source)
    if not oracle_cols:
        log("Could not parse Oracle HTML headers from the dump preamble.")
        return 0
    log(f"Oracle HTML headers={len(oracle_cols)}")
    validate_headers(oracle_cols, headers)
    log("OK: Oracle headers match template C:AN. No convert run.")
    return 0


def values_as_com_array(df: pd.DataFrame) -> list[list]:
    out: list[list] = []
    for row in df.itertuples(index=False, name=None):
        out.append([to_com(v) for v in row])
    return out


def col_headers(ws, first: int, last: int) -> list[str]:
    return [ws.Cells(1, c).Value for c in range(first, last + 1)]


def last_used_row(ws) -> int:
    used = ws.UsedRange
    used_last = int(used.Row + used.Rows.Count - 1)
    col_last = [
        int(ws.Cells(ws.Rows.Count, 3).End(XL_UP).Row),
        int(ws.Cells(ws.Rows.Count, 41).End(XL_UP).Row),
        int(ws.Cells(ws.Rows.Count, 1).End(XL_UP).Row),
    ]
    return max([used_last, *col_last])


def last_used_col(ws, header_row: int = 1) -> int:
    """Rightmost column with a header (Juanita Raw Data is A:BP = 68)."""
    last = int(ws.Cells(header_row, ws.Columns.Count).End(XL_TO_LEFT).Column)
    return max(last, VALUE_LAST_COL)


def pivot_source_is_external(source) -> bool:
    """True when SourceData points at another workbook / absolute path (Juanita PC leftovers)."""
    if source is None:
        return False
    # Range COM objects are already in-workbook — leave them alone.
    if not isinstance(source, (str, bytes)):
        try:
            # Some COM wrappers expose SourceData as a Range
            _ = source.Address
            return False
        except Exception:
            pass
    s = str(source).strip()
    if not s:
        return False
    # External workbook refs look like: \\path\[file.xlsb]Sheet'!... or [file.xlsb]Sheet'!...
    if "[" in s and "]" in s:
        return True
    if s.startswith("\\\\") or re.match(r"^[A-Za-z]:\\", s):
        return True
    return False


def retarget_external_pivot_caches(wb, ws_raw, last_data: int) -> int:
    """
    Point any pivot cache still aimed at Juanita's old local path (or any external
    workbook) at this workbook's Raw Data, so RefreshTable succeeds.

    Use the same SourceData string style as the healthy caches in her template
    ('Raw Data'!C1:C68) — assigning a huge Range object has crashed Excel.
    """
    del last_data  # kept for call-site clarity; Juanita caches use column-span form
    last_col = last_used_col(ws_raw)
    # Match working caches in excel_formulas.txt: "'Raw Data'!C1:C68"
    source_str = f"'Raw Data'!C1:C{last_col}"
    fixed = 0
    try:
        caches = wb.PivotCaches()
        count = int(caches.Count)
    except Exception as exc:
        log(f"Could not enumerate PivotCaches: {exc}")
        return 0
    for i in range(1, count + 1):
        try:
            pc = caches(i)
            src = pc.SourceData
        except Exception as exc:
            log(f"  pivot cache #{i}: could not read SourceData ({exc})")
            continue
        if not pivot_source_is_external(src):
            continue
        log(f"  pivot cache #{i}: retargeting external source -> {source_str}")
        log(f"    was: {str(src)[:220]!r}")
        try:
            pc.SourceData = source_str
            fixed += 1
        except Exception as exc:
            try:
                pc.SourceData = f"'Raw Data'!R1C1:R{int(ws_raw.UsedRange.Row + ws_raw.UsedRange.Rows.Count - 1)}C{last_col}"
                fixed += 1
            except Exception as exc2:
                log(f"  pivot cache #{i}: retarget failed: {exc} / {exc2}")
    return fixed


def _col_letter(col: int) -> str:
    """1-based column index -> Excel letter(s)."""
    letters = []
    n = col
    while n:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


# Pivot sheets that historically kill Excel on RefreshTable even after SourceData
# retarget (corrupt/legacy layout from Juanita's YE 2025 file). We still retarget
# their cache so a manual Refresh in Excel works; we just don't RefreshTable here.
SKIP_PIVOT_REFRESH_SHEETS = {"comparisons"}


def refresh_all_pivots(wb) -> tuple[int, int, int]:
    """Refresh every pivot table except known-toxic sheets. Returns (ok, failed, skipped)."""
    refreshed = 0
    failed = 0
    skipped = 0
    sheets: list[tuple[str, object]] = []
    for sh in wb.Worksheets:
        try:
            name = str(sh.Name)
        except Exception:
            name = "?"
        sheets.append((name, sh))
    for name, sh in sheets:
        if name.strip().lower() in SKIP_PIVOT_REFRESH_SHEETS:
            try:
                n = int(sh.PivotTables().Count)
            except Exception:
                n = 0
            if n:
                log(f"  skipping refresh on {name!r} ({n} pivot(s) — retarget only; refresh in Excel)")
                skipped += n
            continue
        try:
            count = int(sh.PivotTables().Count)
        except Exception:
            count = 0
        for i in range(1, count + 1):
            try:
                sh.PivotTables(i).RefreshTable()
                refreshed += 1
            except Exception as exc:
                failed += 1
                log(f"  pivot refresh failed on {name!r} #{i}: {exc}")
                msg = str(exc).lower()
                if "remote procedure call" in msg or "-2147023170" in str(exc):
                    log("  Excel COM died during pivot refresh; aborting further refreshes")
                    return refreshed, failed, skipped
    return refreshed, failed, skipped


def build_workbook(source: Path, template: Path, dest: Path, skip_pivots: bool = False) -> dict:
    import win32com.client as win32

    dest.parent.mkdir(parents=True, exist_ok=True)
    df, oracle_cols = load_oracle_values(source)
    n = len(df)
    last_data = n + 1  # header is row 1
    work_dir = Path(tempfile.mkdtemp(prefix="everde-load-board-"))
    local_book = work_dir / dest.name
    log(f"Copying template locally: {template.name}")
    shutil.copy2(template, local_book)

    excel = None
    wb = None
    stats: dict = {
        "source": str(source),
        "template": str(template),
        "output": str(dest),
        "rows": n,
    }
    try:
        excel = win32.DispatchEx("Excel.Application")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AskToUpdateLinks = False
        try:
            excel.ScreenUpdating = False
        except Exception:
            pass
        try:
            excel.EnableEvents = False
        except Exception:
            pass

        log(f"Opening {local_book}")
        wb = excel.Workbooks.Open(str(local_book), ReadOnly=False, UpdateLinks=0)
        try:
            excel.Calculation = XL_CALC_MANUAL
        except Exception as exc:
            log(f"Could not set manual calculation yet: {exc}")
        try:
            ws = wb.Worksheets("Raw Data")
        except Exception as exc:
            raise SystemExit(f"Template is missing 'Raw Data' tab: {exc}") from exc

        template_cols = col_headers(ws, VALUE_FIRST_COL, VALUE_LAST_COL)
        validate_headers(oracle_cols, template_cols)

        left_formulas = [ws.Range("A2").Formula, ws.Range("B2").Formula]
        right_formulas = []
        for c in range(41, 69):  # AO:BP
            right_formulas.append(ws.Cells(2, c).Formula)
        if not str(left_formulas[0]).startswith("=") or not str(right_formulas[0]).startswith("="):
            raise SystemExit("Template row 2 is missing Juanita formulas on A:B / AO:BP")

        old_last = last_used_row(ws)
        log(f"Template Raw Data last row={old_last}; writing {n} Oracle rows")

        if old_last > 1:
            ws.Range(f"A2:BP{old_last}").ClearContents()

        ws.Range("A2").Formula = left_formulas[0]
        ws.Range("B2").Formula = left_formulas[1]
        for i, formula in enumerate(right_formulas):
            ws.Cells(2, 41 + i).Formula = formula

        log("Pasting Oracle values into C:AN ...")
        data = values_as_com_array(df)
        chunk = 8000
        for i in range(0, len(data), chunk):
            part = data[i : i + chunk]
            r1 = 2 + i
            r2 = r1 + len(part) - 1
            log(f"  paste rows {r1}-{r2}")
            ws.Range(ws.Cells(r1, VALUE_FIRST_COL), ws.Cells(r2, VALUE_LAST_COL)).Value = part
        ws.Range(f"Q2:R{last_data}").NumberFormat = "MM/DD/YYYY"
        ws.Range(f"Z2:Z{last_data}").NumberFormat = "MM/DD/YYYY"

        log("Filling formulas A:B and AO:BP ...")
        if n > 1:
            ws.Range(f"A2:B{last_data}").FillDown()
            ws.Range(f"AO2:BP{last_data}").FillDown()

        if old_last > last_data:
            log(f"Deleting leftover template rows {last_data + 1}:{old_last}")
            ws.Range(f"{last_data + 1}:{old_last}").Delete()

        log("Calculating ...")
        excel.Calculation = XL_CALC_AUTOMATIC
        excel.CalculateUntilAsyncQueriesDone()

        # Jonathan 2026-11-30: Meredith placeholder rates re-price Est. Line Charges Sysdate
        # on shipped Retail orders. Discover new placeholder-lane orders, then apply
        # overrides onto T (Est Sysdate) and BF (Frt Rec No OE) before pivots / publish.
        ov_csv = _est_override_csv()
        if ov_csv is not None:
            try:
                from est_sysdate_overrides import (
                    discover_and_append_placeholder_orders,
                    find_prior_ytd_xlsb,
                    load_raw_xlsb,
                )
                import os as _os

                kit = Path(
                    (_os.environ.get("FREIGHT_HANDOFF_KIT") or r"C:\Users\isunderland\FreightHandoff").strip()
                )
                wb.Save()
                raw_now = load_raw_xlsb(Path(local_book))
                prior = find_prior_ytd_xlsb(kit, current_name=Path(dest).name if dest else None)
                qlog = kit / "_pipeline" / "_quality_log"
                disc = discover_and_append_placeholder_orders(
                    raw_now, prior, ov_csv, quality_log=qlog
                )
                if disc.get("appended"):
                    log(
                        f"Auto-appended {disc['appended']} new placeholder-lane "
                        f"Order #s to {ov_csv.name}"
                    )
                if disc.get("needs_manual"):
                    log(
                        f"WARNING: {disc['needs_manual']} new placeholder-lane orders "
                        f"have no prior Est — see {qlog / 'new_placeholder_orders_WARN.txt'} "
                        f"(convert/email continues)"
                    )
            except Exception as exc:
                log(f"Placeholder discovery warning (continuing with existing CSV): {exc}")

            n_ov = apply_est_sysdate_overrides_excel(ws, last_data, ov_csv)
            log(f"Est Sysdate placeholder overrides applied: {n_ov} order(s) from {ov_csv.name}")
            excel.CalculateUntilAsyncQueriesDone()
        else:
            log("No est_sysdate_overrides.csv found — skipping placeholder overrides")

        if skip_pivots:
            log("Skipping pivot refresh (--skip-pivots)")
        else:
            log("Retargeting external pivot caches (Juanita PC path leftovers) ...")
            fixed = retarget_external_pivot_caches(wb, ws, last_data)
            log(f"Pivot caches retargeted={fixed}")
            # Persist SourceData fix before refresh — refresh has crashed Excel before.
            try:
                wb.Save()
                log("Saved workbook after pivot retarget (pre-refresh)")
            except Exception as exc:
                log(f"Pre-refresh save warning: {exc}")
            log("Refreshing pivot tables ...")
            refreshed, failed, skipped = refresh_all_pivots(wb)
            log(f"Pivots refreshed={refreshed} failed={failed} skipped={skipped}")
            if failed:
                log(
                    f"WARNING: {failed} pivot table(s) still failed after retargeting. "
                    "Raw Data + formulas are saved; open Comparisons in Excel and Refresh if needed."
                )
            try:
                excel.CalculateUntilAsyncQueriesDone()
            except Exception as exc:
                log(f"Calculate after pivots skipped: {exc}")

        # If Excel died mid-pivot, reopen the local book for formula check + final save.
        try:
            _ = ws.Name
            excel_alive = True
        except Exception:
            excel_alive = False
        if not excel_alive:
            log("Excel session died; reopening workbook for final save ...")
            try:
                if excel is not None:
                    try:
                        excel.Quit()
                    except Exception:
                        pass
                excel = win32.DispatchEx("Excel.Application")
                excel.Visible = False
                excel.DisplayAlerts = False
                excel.AskToUpdateLinks = False
                wb = excel.Workbooks.Open(str(local_book), ReadOnly=False, UpdateLinks=0)
                ws = wb.Worksheets("Raw Data")
            except Exception as exc:
                raise SystemExit(
                    f"Excel died during pivot refresh and reopen failed: {exc}. "
                    f"Check local book at {local_book}"
                ) from exc

        week_val = ws.Range("AO2").Value
        month_val = ws.Range("AP2").Value
        ship_val = ws.Range("AQ2").Value
        stats["sample_week"] = week_val
        stats["sample_month"] = month_val
        stats["sample_ship_type"] = ship_val
        stats["output_rows"] = last_used_row(ws) - 1
        log(f"Sample row2 WEEK={week_val!r} MONTH={month_val!r} SHIP TYPE={ship_val!r}")
        if is_excel_error(week_val) or is_excel_error(month_val) or not month_val:
            raise SystemExit(
                f"WEEK/MONTH formulas did not calculate (WEEK={week_val!r} MONTH={month_val!r}). "
                "Actual Ship Date likely did not match Lookup Tab dates."
            )

        try:
            excel.ScreenUpdating = True
        except Exception:
            pass
        wb.Save()
        wb.Close(SaveChanges=True)
        wb = None
        log(f"Copying result to {dest}")
        copy_with_retry(local_book, dest)
        stats["output_size"] = dest.stat().st_size
        return stats
    finally:
        if wb is not None:
            try:
                wb.Close(SaveChanges=False)
            except Exception:
                pass
        if excel is not None:
            try:
                excel.ScreenUpdating = True
                excel.EnableEvents = True
                excel.Calculation = XL_CALC_AUTOMATIC
                excel.Quit()
            except Exception:
                pass
        shutil.rmtree(work_dir, ignore_errors=True)


def fingerprint(path: Path) -> dict:
    st = path.stat()
    return {
        "name": path.name,
        "size": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
    }


def already_processed(source: Path, force: bool) -> bool:
    if force:
        return False
    sp = state_path()
    if not sp.is_file():
        return False
    try:
        prev = json.loads(sp.read_text(encoding="utf-8"))
    except Exception:
        return False
    now = fingerprint(source)
    prev_src = prev.get("source") or {}
    return prev_src.get("size") == now["size"] and prev_src.get("mtime") == now["mtime"]


def save_state(source: Path, dest: Path, stats: dict) -> None:
    sp = state_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": fingerprint(source),
        "output": fingerprint(dest),
        "rows": stats.get("rows"),
        "processedAt": datetime.now(timezone.utc).isoformat(),
    }
    sp.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def run(args: argparse.Namespace) -> int:
    if args.validate_headers:
        return validate_headers_cli(args)
    if args.from_archive:
        moved = move_live_dumps_to_archive()
        source = args.source and Path(args.source) or find_newest_oracle(archive_dir())
        if source is None:
            source = find_newest_oracle_anywhere()
        if source is None:
            log(f"No Oracle Load Board dump in {oracle_live_dir()} or {archive_dir()}")
            return 0
        if moved:
            log(f"Staged {len(moved)} dump(s) into archive; converting {source.name}")
    else:
        if not args.source:
            raise SystemExit("--source is required unless --from-archive")
        source = Path(args.source)
    if not source.is_file():
        raise SystemExit(f"Oracle dump not found: {source}")

    generated = datetime.now()
    out_dir = Path(args.output) if args.output else output_dir()
    template = choose_template(args, generated)
    dest = out_dir / output_name(template, generated)
    mark = " (fill rate updated)" if FILL_RATE_MARK in template.name.lower() else ""
    log(f"Using template{mark}: {template.name}")

    if already_processed(source, args.force):
        log(f"Already processed {source.name} (same size/mtime). Use --force to rebuild.")
        return 0

    newest_out = find_newest_template([out_dir, weekly_drop()])
    if not args.force and newest_out and newest_out.stat().st_size > 1_000_000:
        if newest_out.stat().st_mtime >= source.stat().st_mtime:
            log(f"Output already up to date vs dump: {newest_out.name}")
            wd = weekly_drop()
            wd.mkdir(parents=True, exist_ok=True)
            wd_dest = wd / newest_out.name
            if newest_out.resolve() != wd_dest.resolve() and (
                not wd_dest.exists() or wd_dest.stat().st_mtime < newest_out.stat().st_mtime
            ):
                log(f"Copying to WeeklyDrop: {wd_dest}")
                copy_with_retry(newest_out, wd_dest)
            save_state(source, newest_out, {"rows": None})
            return 0

    pandas_src, src_tmp = prepare_oracle_for_pandas(source)
    try:
        as_of = parse_as_of_from_oracle(pandas_src)
        log(f"Source:   {source}")
        log(f"Pandas:   {pandas_src}")
        log(f"Template: {template}")
        log(f"Ship To:  {as_of:%Y-%m-%d}")
        log(f"Generated {generated_stamp(generated)} -> {dest.name}")
        log(f"Output:   {dest}")

        stats = build_workbook(pandas_src, template, dest, skip_pivots=args.skip_pivots)
        wd = weekly_drop()
        wd.mkdir(parents=True, exist_ok=True)
        wd_dest = wd / dest.name
        if dest.resolve() != wd_dest.resolve():
            log(f"Copying to WeeklyDrop: {wd_dest}")
            copy_with_retry(dest, wd_dest)
        save_state(source, dest, stats)
        log(f"Done. rows={stats['rows']} size={stats.get('output_size')} sample_month={stats.get('sample_month')!r}")
        log(f"Juanita:  {dest}")
        log(f"WeeklyDrop: {wd_dest}")
        return 0
    finally:
        if src_tmp:
            shutil.rmtree(src_tmp, ignore_errors=True)


def main() -> int:
    p = argparse.ArgumentParser(description="Build Juanita Load Board xlsb from Oracle dump")
    p.add_argument("--source", help="Oracle Load Board .xlsx")
    p.add_argument("--template", help="Existing Everde Freight Data YTD .xlsb (formulas + pivots)")
    p.add_argument("--output", help="Output directory (default: Juanita Load Board 2026 folder)")
    p.add_argument("--from-archive", action="store_true", help="Use newest dump on OracleShare or WeeklyDrop\\archive")
    p.add_argument("--force", action="store_true", help="Rebuild even if this dump was already processed")
    p.add_argument("--skip-pivots", action="store_true", help="Paste + formulas only (faster debug)")
    p.add_argument(
        "--validate-headers",
        action="store_true",
        help="Check the chosen Juanita template C:AN vs Oracle dump headers; do not convert",
    )
    args = p.parse_args()
    try:
        return run(args)
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
