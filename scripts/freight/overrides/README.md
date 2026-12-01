# Est. Line Charges Sysdate overrides

**Source:** Jonathan Saperstein, 2026-11-30 (`est_sysdate_overrides.csv`).  
**Policy (Ivan 2026-12-01):** Auto-correct every Monday and **still send** the Freight Dashboard email. WARN files are for follow-up, not for blocking publish.

Meredith’s quote-placeholder piece rates re-price Retail `Est. Line Charges Sysdate` (feeds `Frt Rec (No OE changes)`).

## Monday behavior

| Step | Behavior |
|---|---|
| Raw-vs-raw report | `_quality_log/raw_vs_raw_YYYY-MM-DD.txt` |
| Auto-append | New Retail orders on placeholder lanes with a **prior-week Est** → added to this CSV |
| Auto-freeze | Shared Retail orders whose Est jumped a lot vs prior → override = prior Est (self-heal) |
| Apply overrides | Scale Est Sysdate + Frt Rec No OE to `override_est` |
| WARN (no email block) | `est_sysdate_restatement_WARN.txt`, `new_placeholder_orders_WARN.txt` → email action items |
| Hard email block | Only `source_integrity_STOP.txt` (dupes / bad source) |

Brand-new placeholder-looking orders with **no prior Est** are WARNed (not invented). Email still goes out.
