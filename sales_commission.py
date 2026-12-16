"""
Sales commission ledger + QuickBooks payment sync (no Flask imports — wired from server.py).
"""
from __future__ import annotations

import calendar
import json
import logging
import os
import secrets
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

COMMISSION_LEDGER_TAB = os.environ.get("COMMISSION_LEDGER_TAB", "Commission Ledger")
# Reps are paid 10% of what the customer pays (the Independent Sales Representative Agreement).
COMMISSION_RATE_DEFAULT = 0.10

LEDGER_HEADERS: List[str] = [
    "Invoice QBO Id",
    "Invoice #",
    "Order #s",
    "Rep",
    "Product subtotal",
    "Commission %",
    "Commission $",
    "Customer paid",
    "Invoice paid date",
    "Rep pay due",
    "Rep paid",
    "Rep paid date",
    "Notes",
]

_REP_KEYS = ("REP", "Rep", "Referral", "Sales Rep", "rep")
_REP_HEADER_NAMES = frozenset({"rep", "referral", "sales rep"})


def _col_letter(idx0: int) -> str:
    n = idx0 + 1
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_sales_portal_users() -> List[Dict[str, Any]]:
    raw = (os.environ.get("SALES_PORTAL_USERS") or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.error("SALES_PORTAL_USERS is not valid JSON")
        return []
    if not isinstance(data, list):
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        u = str(item.get("username") or "").strip()
        p = str(item.get("password") or "")
        role = str(item.get("role") or "rep").strip().lower()
        rep_name = str(item.get("repName") or item.get("rep_name") or "").strip()
        if u and p:
            out.append(
                {
                    "username": u,
                    "password": p,
                    "role": "admin" if role == "admin" else "rep",
                    "repName": rep_name,
                }
            )
    return out


def find_sales_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    u_in = str(username or "").strip()
    p_in = str(password or "")
    if not u_in or not p_in:
        return None
    for rec in parse_sales_portal_users():
        if not secrets.compare_digest(rec["username"], u_in):
            continue
        if secrets.compare_digest(rec["password"], p_in):
            return rec
    return None


def _find_rep_column_index(headers: List[str]) -> Optional[int]:
    for i, h in enumerate(headers):
        if str(h or "").strip().lower() in _REP_HEADER_NAMES:
            return i
    # Legacy submit writes rep to AQ (0-based index 42)
    if len(headers) > 42:
        return 42
    return None


def _rep_value_from_order_dict(
    od: dict,
    headers: Optional[List[str]] = None,
    padded_row: Optional[List[Any]] = None,
) -> str:
    if not od:
        od = {}
    for k in _REP_KEYS:
        v = str(od.get(k) or "").strip()
        if v:
            return v
    for hk, hv in od.items():
        if str(hk or "").strip().lower() in _REP_HEADER_NAMES:
            v = str(hv or "").strip()
            if v:
                return v
    if headers is not None and padded_row is not None:
        idx = _find_rep_column_index(headers)
        if idx is not None and idx < len(padded_row):
            v = str(padded_row[idx] or "").strip()
            if v:
                return v
    return ""


def _parse_order_ids_from_cell(cell: Any) -> List[str]:
    return [p.strip() for p in str(cell or "").split(",") if p.strip()]


def _rep_from_order_ids_cell(cell: Any, lookup: Dict[str, str]) -> str:
    if not lookup:
        return ""
    names: List[str] = []
    for oid in _parse_order_ids_from_cell(cell):
        r = str(lookup.get(oid) or "").strip()
        if r:
            names.append(r)
    return names[0] if names else ""


def _production_orders_range() -> str:
    """
    Range for sales portal reads. Must include column AQ+ (Sales Rep).
    ORDERS_RANGE on Render is often Production Orders!A1:AP, which stops before AQ.
    """
    explicit = (os.environ.get("SALES_PORTAL_ORDERS_RANGE") or "").strip()
    if explicit:
        return explicit
    tab = (os.environ.get("PRODUCTION_ORDERS_PB_SHEET_TAB") or "Production Orders").strip()
    return f"{tab}!A1:AZ"


def _commission_rate() -> float:
    """Always 10%: an old COMMISSION_RATE setting on the server no longer changes it."""
    return COMMISSION_RATE_DEFAULT


def restate_unpaid_ledger_rate(service, spreadsheet_id: str, rate: Optional[float] = None) -> Dict[str, Any]:
    """Commission Ledger rows the rep hasn't been paid for yet get the current rate (Commission % and Commission $ from
    the product subtotal). Rows already paid stay as they were paid."""
    rate = _commission_rate() if rate is None else rate
    pct = round(rate * 100.0, 2)
    headers, vals = read_ledger_all(service, spreadsheet_id)
    if len(vals) < 2 or headers[:len(LEDGER_HEADERS)] != LEDGER_HEADERS[:len(headers[:len(LEDGER_HEADERS)])]:
        return {"updated": 0}
    ip, ic, isub, ipaid = (LEDGER_HEADERS.index(h) for h in ("Commission %", "Commission $", "Product subtotal", "Rep paid"))
    data = []
    for ri, r in enumerate(vals[1:], start=2):
        row = list(r) + [""] * len(LEDGER_HEADERS)
        if not str(row[0] or "").strip() or _is_rep_paid_flag(row[ipaid]):
            continue
        try:
            sub = float(str(row[isub]).replace("$", "").replace(",", "") or 0)
            cur = float(str(row[ip]).replace("%", "") or 0)
        except ValueError:
            continue
        comm = round(sub * rate, 2)
        try:
            same = abs(cur - pct) < 0.001 and abs(float(str(row[ic]).replace("$", "").replace(",", "") or 0) - comm) < 0.005
        except ValueError:
            same = False
        if same:
            continue
        c0, c1 = _col_letter(ip), _col_letter(ic)
        data.append({"range": f"{COMMISSION_LEDGER_TAB}!{c0}{ri}:{c1}{ri}", "values": [[pct, comm]]})
    if data:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"valueInputOption": "USER_ENTERED", "data": data}).execute()
    return {"updated": len(data)}


def read_production_order_rows(
    service, spreadsheet_id: str
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """All Production Orders rows as header-keyed dicts (rows padded to header width)."""
    try:
        res = (
            service.spreadsheets()
            .values()
            .get(
                spreadsheetId=spreadsheet_id,
                range=_production_orders_range(),
                majorDimension="ROWS",
            )
            .execute()
        )
    except Exception as e:
        logger.warning("read_production_order_rows failed: %s", e)
        return [], []
    vals = res.get("values") or []
    if len(vals) < 2:
        return [], []
    headers = [str(h or "").strip() for h in vals[0]]
    rep_idx = _find_rep_column_index(headers)
    if rep_idx is None:
        while len(headers) <= 42:
            headers.append("")
        if not str(headers[42] or "").strip():
            headers[42] = "Sales Rep"
        rep_idx = 42
    elif not str(headers[rep_idx] or "").strip():
        headers[rep_idx] = "Sales Rep"
    out: List[Dict[str, Any]] = []
    for r in vals[1:]:
        pad = (r or []) + [""] * max(0, len(headers) - len(r))
        rowd = {headers[i]: pad[i] for i in range(len(headers))}
        rep_val = _rep_value_from_order_dict(rowd, headers, pad)
        if rep_val and rep_idx is not None:
            rowd["Sales Rep"] = rep_val
        out.append(rowd)
    return headers, out


def build_order_rep_lookup(service, spreadsheet_id: str) -> Dict[str, str]:
    """Map Production Orders Order # -> REP (or Referral / Sales Rep)."""
    _, rows = read_production_order_rows(service, spreadsheet_id)
    lookup: Dict[str, str] = {}
    for rowd in rows:
        oid = str(rowd.get("Order #") or "").strip()
        rep = _rep_value_from_order_dict(rowd) or str(rowd.get("Sales Rep") or "").strip()
        if oid and rep:
            lookup[oid] = rep
    return lookup


def _rep_name_matches(rep: str, rep_filter: Optional[str]) -> bool:
    if not rep_filter:
        return True
    return str(rep or "").strip().lower() == str(rep_filter).strip().lower()


def _sheet_sales_and_commission(
    rowd: Dict[str, Any], rate: float
) -> Tuple[float, float, float, float]:
    try:
        unit_price = float(rowd.get("Price") or 0)
    except (TypeError, ValueError):
        unit_price = 0.0
    try:
        qty = float(rowd.get("Quantity") or 1)
    except (TypeError, ValueError):
        qty = 1.0
    if qty <= 0:
        qty = 1.0
    subtotal = round(unit_price * qty, 2)
    comm = round(subtotal * rate, 2)
    return unit_price, qty, subtotal, comm


def _dedupe_production_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One row per Order # (front/back rows share an order number)."""
    by_oid: Dict[str, Dict[str, Any]] = {}

    def extended(r: Dict[str, Any]) -> float:
        _, _, sub, _ = _sheet_sales_and_commission(r, 0.0)
        return sub

    for rowd in rows:
        oid = str(rowd.get("Order #") or "").strip()
        if not oid:
            continue
        prev = by_oid.get(oid)
        if prev is None or extended(rowd) >= extended(prev):
            by_oid[oid] = rowd
    return list(by_oid.values())


def _build_ledger_by_order_id(
    ledger_rows: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    by_oid: Dict[str, Dict[str, Any]] = {}
    for row in ledger_rows:
        for oid in _parse_order_ids_from_cell(row.get("Order #s")):
            by_oid[oid] = row
    return by_oid


def _yn_flag(val: Any) -> str:
    return str(val or "").strip().upper()


def _is_rep_paid_flag(val: Any) -> bool:
    return _yn_flag(val) == "Y"


def _sales_order_from_sheet(
    rowd: Dict[str, Any],
    rep: str,
    rate: float,
    pct: float,
    ledger_by_oid: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    oid = str(rowd.get("Order #") or "").strip()
    unit_price, qty, sheet_sub, sheet_comm = _sheet_sales_and_commission(rowd, rate)
    ledger = ledger_by_oid.get(oid)

    if ledger:
        try:
            sales = float(ledger.get("Product subtotal") or sheet_sub)
        except (TypeError, ValueError):
            sales = sheet_sub
        try:
            commission = float(ledger.get("Commission $") or sheet_comm)
        except (TypeError, ValueError):
            commission = sheet_comm
        customer_paid = _yn_flag(ledger.get("Customer paid")) or "N"
        rep_paid = _yn_flag(ledger.get("Rep paid")) or "N"
        invoice_qbo_id = str(ledger.get("Invoice QBO Id") or "").strip()
        invoice_num = str(ledger.get("Invoice #") or "").strip()
        invoice_paid_date = str(ledger.get("Invoice paid date") or "").strip()
        rep_pay_due = str(ledger.get("Rep pay due") or "").strip()
    else:
        sales = sheet_sub
        commission = sheet_comm
        customer_paid = "N"
        rep_paid = "N"
        invoice_qbo_id = ""
        invoice_num = ""
        invoice_paid_date = ""
        rep_pay_due = ""

    return {
        "orderId": oid,
        "rep": rep,
        "company": str(rowd.get("Company Name") or "").strip(),
        "design": str(rowd.get("Design") or "").strip(),
        "product": str(rowd.get("Product") or "").strip(),
        "quantity": qty,
        "unitPrice": unit_price,
        "salesAmount": sales,
        "commission": commission,
        "commissionPct": pct,
        "stage": str(rowd.get("Stage") or "").strip(),
        "dueDate": str(rowd.get("Due Date") or "").strip(),
        "customerPaid": customer_paid,
        "repPaid": rep_paid,
        "invoiceQboId": invoice_qbo_id,
        "invoiceNum": invoice_num,
        "invoicePaidDate": invoice_paid_date,
        "repPayDue": rep_pay_due,
    }


def _empty_rep_bucket() -> Dict[str, Any]:
    return {
        "owed": 0.0,
        "unpaidCommission": 0.0,
        "orders": [],
        "pipelineOrders": [],
        "commissionRows": [],
    }


def _add_order_to_bucket(bucket: Dict[str, Any], order: Dict[str, Any]) -> None:
    bucket["orders"].append(order)
    bucket["pipelineOrders"].append(order)
    try:
        comm = float(order.get("commission") or 0)
    except (TypeError, ValueError):
        comm = 0.0
    bucket["unpaidCommission"] += comm
    if _yn_flag(order.get("customerPaid")) == "Y" and not _is_rep_paid_flag(order.get("repPaid")):
        bucket["owed"] += comm


def _dashboard_group_key(order: Dict[str, Any]) -> str:
    """One payout row per invoice (or one estimated row per uninvoiced order)."""
    qbo = str(order.get("invoiceQboId") or "").strip()
    if qbo:
        return f"qbo:{qbo}"
    num = str(order.get("invoiceNum") or "").strip()
    if num:
        return f"inv:{str(order.get('rep') or '').strip().lower()}:{num}"
    return f"ord:{str(order.get('rep') or '').strip().lower()}:{str(order.get('orderId') or '').strip()}"


def _unique_join(values) -> str:
    seen: List[str] = []
    for v in values:
        s = str(v or "").strip()
        if s and s not in seen:
            seen.append(s)
    return ", ".join(seen)


def _as_qty(val: Any) -> float:
    try:
        n = float(val or 0)
    except (TypeError, ValueError):
        return 0.0
    return n if n > 0 else 0.0


def _qty_display(qty: float) -> Any:
    if abs(qty - round(qty)) < 1e-9:
        return int(round(qty))
    return round(qty, 2)


def merge_dashboard_group(members: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Collapse production-order lines that share an invoice into one payout row.

    Sales and commission come from the invoice (ledger) once — invoice total
    less shipping — not from each design line. Quantity is total pieces.
    """
    if not members:
        return {}
    first = dict(members[0])
    invoiced = bool(
        str(first.get("invoiceQboId") or "").strip()
        or str(first.get("invoiceNum") or "").strip()
    )
    qty = sum(_as_qty(m.get("quantity")) for m in members)
    if invoiced:
        try:
            sales = float(first.get("salesAmount") or 0)
        except (TypeError, ValueError):
            sales = 0.0
        try:
            commission = float(first.get("commission") or 0)
        except (TypeError, ValueError):
            commission = 0.0
    else:
        sales = 0.0
        commission = 0.0
        for m in members:
            try:
                sales += float(m.get("salesAmount") or 0)
            except (TypeError, ValueError):
                pass
            try:
                commission += float(m.get("commission") or 0)
            except (TypeError, ValueError):
                pass
    first["orderId"] = _unique_join(m.get("orderId") for m in members)
    first["orderIds"] = [
        str(m.get("orderId") or "").strip()
        for m in members
        if str(m.get("orderId") or "").strip()
    ]
    first["company"] = _unique_join(m.get("company") for m in members) or str(
        first.get("company") or ""
    )
    first["design"] = _unique_join(m.get("design") for m in members)
    first["product"] = _unique_join(m.get("product") for m in members)
    first["quantity"] = _qty_display(qty)
    first["salesAmount"] = round(sales, 2)
    first["commission"] = round(commission, 2)
    first["stage"] = _unique_join(m.get("stage") for m in members)
    first["lineCount"] = len(members)
    return first


def group_dashboard_orders(orders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    keys: List[str] = []
    for order in orders:
        key = _dashboard_group_key(order)
        if key not in groups:
            groups[key] = []
            keys.append(key)
        groups[key].append(order)
    return [merge_dashboard_group(groups[key]) for key in keys]


def build_sales_dashboard(
    service,
    spreadsheet_id: str,
    rep_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Unpaid-to-rep invoices (and uninvoiced sheet estimates), one row per invoice.

    Commission is the invoice merchandise total (less shipping) times the rep rate.
    QuickBooks (via Commission Ledger) supplies that total and customer-paid status.
    """
    rate = _commission_rate()
    pct = round(rate * 100.0, 2)
    headers, prod_rows = read_production_order_rows(service, spreadsheet_id)
    rep_lookup = build_order_rep_lookup(service, spreadsheet_id)
    _, ledger_vals = read_ledger_all(service, spreadsheet_id)
    ledger_rows = ledger_rows_admin(ledger_vals, rep_lookup)
    ledger_by_oid = _build_ledger_by_order_id(ledger_rows)

    summary_by_rep: Dict[str, Dict[str, Any]] = {}
    raw_orders: List[Dict[str, Any]] = []

    rows_with_rep = 0
    for rowd in _dedupe_production_rows(prod_rows):
        rep = _rep_value_from_order_dict(rowd) or str(rowd.get("Sales Rep") or "").strip()
        if rep:
            rows_with_rep += 1
        if not rep or not _rep_name_matches(rep, rep_filter):
            continue
        order = _sales_order_from_sheet(rowd, rep, rate, pct, ledger_by_oid)
        if _is_rep_paid_flag(order.get("repPaid")):
            continue
        raw_orders.append(order)

    all_orders = group_dashboard_orders(raw_orders)
    for order in all_orders:
        _add_order_to_bucket(
            summary_by_rep.setdefault(str(order.get("rep") or "").strip(), _empty_rep_bucket()),
            order,
        )

    if rep_filter:
        target = rep_filter.strip().lower()
        bucket = _empty_rep_bucket()
        rep_display = rep_filter.strip()
        for name, b in summary_by_rep.items():
            if name.lower() == target:
                bucket = b
                rep_display = name
                break
        bucket["owed"] = round(bucket["owed"], 2)
        bucket["unpaidCommission"] = round(bucket["unpaidCommission"], 2)
        bucket["commission"] = bucket["owed"]
        bucket["pipelineCommission"] = bucket["unpaidCommission"]
        rep_col_idx = _find_rep_column_index(headers) if headers else None
        return {
            "rep": rep_display,
            "owed": bucket["owed"],
            "unpaidCommission": bucket["unpaidCommission"],
            "orders": bucket["orders"],
            "pipelineOrders": bucket["orders"],
            "commissionRows": bucket["orders"],
            "rows": bucket["orders"],
            "meta": {
                "sheetRange": _production_orders_range(),
                "productionRowCount": len(prod_rows),
                "rowsWithRep": rows_with_rep,
                "repColumn": (
                    headers[rep_col_idx]
                    if rep_col_idx is not None and headers and rep_col_idx < len(headers)
                    else ""
                ),
                "repColumnIndex": rep_col_idx,
            },
        }

    for bucket in summary_by_rep.values():
        bucket["owed"] = round(bucket["owed"], 2)
        bucket["unpaidCommission"] = round(bucket["unpaidCommission"], 2)
        bucket["commission"] = bucket["owed"]
        bucket["pipelineCommission"] = bucket["unpaidCommission"]

    rep_col_idx = _find_rep_column_index(headers) if prod_rows else None
    rep_col_name = (
        headers[rep_col_idx] if rep_col_idx is not None and headers and rep_col_idx < len(headers) else ""
    )

    return {
        "summaryByRep": summary_by_rep,
        "orders": all_orders,
        "pipelineOrders": all_orders,
        "commissionRows": all_orders,
        "rows": all_orders,
        "meta": {
            "sheetRange": _production_orders_range(),
            "productionRowCount": len(prod_rows),
            "rowsWithRep": rows_with_rep,
            "repColumn": rep_col_name,
            "repColumnIndex": rep_col_idx,
        },
    }


def _enrich_row_rep(rowd: Dict[str, Any], lookup: Optional[Dict[str, str]]) -> Dict[str, Any]:
    rep = str(rowd.get("Rep") or "").strip()
    if rep or not lookup:
        return rowd
    resolved = _rep_from_order_ids_cell(rowd.get("Order #s"), lookup)
    if not resolved:
        return rowd
    out = dict(rowd)
    out["Rep"] = resolved
    return out


def _rep_from_orders(all_order_data: List[dict]) -> Tuple[str, str]:
    names: List[str] = []
    for od in all_order_data or []:
        names.append(_rep_value_from_order_dict(od))
    primary = names[0] if names else ""
    uniq = {n for n in names if n}
    note = ""
    if len(uniq) > 1:
        note = (
            "Multiple REPs on consolidated invoice; commission row uses first order's REP: "
            + repr(primary)
            + "."
        )
    return primary, note


def invoice_product_subtotal_for_commission(inv: dict) -> float:
    """
    Invoice merchandise total for commission: sales lines only.

    Native ShipAmt is a header field and is not part of Line amounts, so it is
    not subtracted again. Shipping / freight / tax / fee sales lines are skipped.
    """
    if not isinstance(inv, dict):
        return 0.0
    lines = inv.get("Line") or []
    if not isinstance(lines, list):
        lines = []
    skip_kw = ("shipping", "freight", "fee", "tax", "surcharge")
    total = 0.0
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        det = str(ln.get("DetailType") or "")
        if det == "TaxLineDetail":
            continue
        if det != "SalesItemLineDetail":
            continue
        try:
            amt = float(ln.get("Amount") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        sid = ln.get("SalesItemLineDetail") or {}
        item_ref = sid.get("ItemRef") if isinstance(sid, dict) else {}
        name = (
            str((item_ref or {}).get("name") or "").lower()
            if isinstance(item_ref, dict)
            else ""
        )
        desc = str(ln.get("Description") or "").lower()
        blob = f"{name} {desc}"
        if any(k in blob for k in skip_kw):
            continue
        total += amt
    return round(max(0.0, total), 2)


def _invoice_balance(inv: dict) -> float:
    try:
        return float(inv.get("Balance") or 0)
    except (TypeError, ValueError):
        return 0.0


def _last_day_of_month(d: date) -> date:
    _, last = calendar.monthrange(d.year, d.month)
    return date(d.year, d.month, last)


def _fmt_mdy_windows_safe(d: date) -> str:
    """M/D/YYYY without %-m (Windows strftime may not support)."""
    return f"{d.month}/{d.day}/{d.year}"


def paid_and_due_dates_safe() -> Tuple[str, str]:
    now = datetime.now()
    try:
        from zoneinfo import ZoneInfo

        now = datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        pass
    d = now.date()
    return _fmt_mdy_windows_safe(d), _fmt_mdy_windows_safe(rep_pay_due_for(d))


def rep_pay_due_for(paid: date) -> date:
    """Rep agreement section 13: the rep is paid at the end of the month FOLLOWING the customer's payment
    (customer pays Dec 10 -> rep is due Jan 31)."""
    nxt = date(paid.year + 1, 1, 1) if paid.month == 12 else date(paid.year, paid.month + 1, 1)
    return _last_day_of_month(nxt)


def realign_rep_pay_due(service, spreadsheet_id: str) -> int:
    """Ledger rows the customer has paid but the rep hasn't been paid for get Rep pay due set from the
    Invoice paid date per the agreement. Rows already paid to the rep stay as they were. Returns rows changed."""
    _, rows = read_ledger_all(service, spreadsheet_id)
    i_cust, i_pdate, i_due, i_rep = (LEDGER_HEADERS.index(h) for h in
                                     ("Customer paid", "Invoice paid date", "Rep pay due", "Rep paid"))
    col = _col_letter(i_due)
    data = []
    for ri, r in enumerate(rows[1:], start=2):
        pad = list(r or []) + [""] * len(LEDGER_HEADERS)
        if not str(pad[0] or "").strip() or _yn_flag(pad[i_cust]) != "Y" or _is_rep_paid_flag(pad[i_rep]):
            continue
        paid_iso = _fmt_day(pad[i_pdate])
        if not paid_iso:
            continue
        want = _fmt_mdy_windows_safe(rep_pay_due_for(date.fromisoformat(paid_iso)))
        if _fmt_day(pad[i_due]) == _fmt_day(want):
            continue
        data.append({"range": f"{COMMISSION_LEDGER_TAB}!{col}{ri}", "values": [[want]]})
    if data:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": data},
        ).execute()
    return len(data)


def ensure_ledger_headers(service, spreadsheet_id: str) -> None:
    rng = f"{COMMISSION_LEDGER_TAB}!A1:{_col_letter(len(LEDGER_HEADERS) - 1)}1"
    try:
        res = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=rng)
            .execute()
        )
        row = (res.get("values") or [[]])[0]
        if row and str(row[0] or "").strip() == LEDGER_HEADERS[0]:
            return
    except Exception as e:
        logger.warning("Commission ledger header read: %s", e)
    body = {"values": [LEDGER_HEADERS]}
    service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=rng,
        valueInputOption="USER_ENTERED",
        body=body,
    ).execute()


def ledger_row_for_pending_invoice(
    inv: dict,
    order_ids: List[str],
    all_order_data: List[dict],
    commission_rate: float,
) -> List[Any]:
    rep, note = _rep_from_orders(all_order_data)
    iid = str(inv.get("Id") or "").strip()
    doc = str(inv.get("DocNumber") or "").strip()
    prod = invoice_product_subtotal_for_commission(inv)
    comm = round(float(prod) * float(commission_rate), 2)
    pct_display = round(float(commission_rate) * 100.0, 2)
    orders_join = ", ".join(str(x).strip() for x in order_ids if str(x).strip())
    return [
        iid,
        doc,
        orders_join,
        rep,
        prod,
        pct_display,
        comm,
        "N",
        "",
        "",
        "N",
        "",
        note,
    ]


def append_ledger_row(service, spreadsheet_id: str, row: List[Any]) -> None:
    ensure_ledger_headers(service, spreadsheet_id)
    service.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=f"{COMMISSION_LEDGER_TAB}!A1",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": [row]},
    ).execute()


def invoice_id_exists_in_ledger(rows_values: List[List[Any]], invoice_id: str) -> bool:
    iid = str(invoice_id or "").strip()
    if not iid:
        return False
    for r in rows_values[1:] or []:
        if not r:
            continue
        if str(r[0] or "").strip() == iid:
            return True
    return False


def maybe_add_invoice_column_updates(
    updates: List[dict],
    headers_row: List[str],
    sheet_name: str,
    order_id_to_rownum: Dict[str, int],
    qbo_invoice_id: str,
    invoice_doc_number: str,
) -> None:
    """
    If Production Orders has optional columns Invoice QBO Id / Invoice #, queue cell updates.
    """
    hdr = _hdr_index(headers_row)
    idx_qbo = hdr.get("invoice qbo id")
    idx_doc = hdr.get("invoice #")
    if idx_doc is None:
        idx_doc = hdr.get("invoice number")
    if idx_qbo is None and idx_doc is None:
        return
    col_qbo = _col_letter(idx_qbo) if idx_qbo is not None else None
    col_doc = _col_letter(idx_doc) if idx_doc is not None else None
    for oid, rownum in order_id_to_rownum.items():
        if col_qbo:
            updates.append(
                {
                    "range": f"{sheet_name}!{col_qbo}{rownum}",
                    "values": [[str(qbo_invoice_id or "").strip()]],
                }
            )
        if col_doc:
            updates.append(
                {
                    "range": f"{sheet_name}!{col_doc}{rownum}",
                    "values": [[str(invoice_doc_number or "").strip()]],
                }
            )


def _hdr_index(headers: List[str]) -> Dict[str, int]:
    return {str(h or "").strip().lower(): i for i, h in enumerate(headers or [])}


def read_ledger_all(service, spreadsheet_id: str) -> Tuple[List[str], List[List[Any]]]:
    rng = f"{COMMISSION_LEDGER_TAB}!A:{_col_letter(len(LEDGER_HEADERS) - 1)}"
    res = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=rng, majorDimension="ROWS")
        .execute()
    )
    vals = res.get("values") or []
    if not vals:
        return LEDGER_HEADERS, []
    headers = [str(x or "").strip() for x in vals[0]]
    if headers[0] != LEDGER_HEADERS[0]:
        return LEDGER_HEADERS, vals
    return headers, vals


def sync_ledger_with_qbo(
    service,
    spreadsheet_id: str,
    qbo_get_invoice_fn: Callable[..., Tuple[Optional[dict], Optional[str]]],
    headers: dict,
    realm_id: str,
    env_override: Optional[str],
) -> Dict[str, Any]:
    """
    For each ledger row not yet Customer paid, GET invoice; if Balance == 0, fill paid dates.
    """
    _, rows = read_ledger_all(service, spreadsheet_id)
    if len(rows) < 2:
        return {"updated": 0, "message": "no ledger rows"}
    paid_col = 7
    paid_date_col = 8
    rep_due_col = 9
    updates = 0
    paid_today, rep_due = paid_and_due_dates_safe()
    for ri, r in enumerate(rows[1:], start=2):
        r = r or []
        pad = list(r) + [""] * len(LEDGER_HEADERS)
        iid = str(pad[0] or "").strip()
        if not iid:
            continue
        cust_paid = str(pad[paid_col] or "").strip().upper()
        if cust_paid == "Y":
            continue
        inv, err = qbo_get_invoice_fn(headers, realm_id, iid, env_override)
        if not inv:
            logger.warning("commission sync: no invoice %s: %s", iid, err)
            continue
        bal = _invoice_balance(inv)
        if bal > 0.009:
            continue
        try:
            total_amt = float(inv.get("TotalAmt") or 0)
        except (TypeError, ValueError):
            total_amt = 0.0
        if total_amt <= 0:
            continue
        c0 = _col_letter(paid_col)
        c1 = _col_letter(paid_date_col)
        c2 = _col_letter(rep_due_col)
        rng = f"{COMMISSION_LEDGER_TAB}!{c0}{ri}:{c2}{ri}"
        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=rng,
            valueInputOption="USER_ENTERED",
            body={"values": [["Y", paid_today, rep_due]]},
        ).execute()
        updates += 1
    return {"updated": updates}


def mark_rep_paid_rows(
    service,
    spreadsheet_id: str,
    invoice_qbo_ids: List[str],
) -> int:
    want = {str(x or "").strip() for x in invoice_qbo_ids if str(x or "").strip()}
    if not want:
        return 0
    _, rows = read_ledger_all(service, spreadsheet_id)
    rep_paid_col = 10
    rep_paid_date_col = 11
    paid_today, _ = paid_and_due_dates_safe()
    changed = 0
    for ri, r in enumerate(rows[1:], start=2):
        r = r or []
        pad = list(r) + [""] * len(LEDGER_HEADERS)
        iid = str(pad[0] or "").strip()
        if iid not in want:
            continue
        cust = str(pad[7] or "").strip().upper()
        if cust != "Y":
            continue
        if str(pad[rep_paid_col] or "").strip().upper() == "Y":
            continue
        c0 = _col_letter(rep_paid_col)
        c1 = _col_letter(rep_paid_date_col)
        rng = f"{COMMISSION_LEDGER_TAB}!{c0}{ri}:{c1}{ri}"
        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=rng,
            valueInputOption="USER_ENTERED",
            body={"values": [["Y", paid_today]]},
        ).execute()
        changed += 1
    return changed


def ledger_rows_for_rep(
    rows: List[List[Any]],
    rep_name: str,
    order_rep_lookup: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    out = []
    if len(rows) < 2:
        return out
    headers = LEDGER_HEADERS
    target = str(rep_name or "").strip().lower()
    for r in rows[1:]:
        pad = (r or []) + [""] * len(headers)
        rowd = {headers[i]: pad[i] for i in range(len(headers))}
        rowd = _enrich_row_rep(rowd, order_rep_lookup)
        rep = str(rowd.get("Rep") or "").strip()
        if rep.lower() == target:
            out.append(rowd)
    return out


def ledger_rows_admin(
    rows: List[List[Any]],
    order_rep_lookup: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Commission rows with a sales rep; house accounts (no rep on any order) excluded."""
    if len(rows) < 2:
        return []
    headers = LEDGER_HEADERS
    out = []
    for r in rows[1:]:
        pad = (r or []) + [""] * len(headers)
        rowd = {headers[i]: pad[i] for i in range(len(headers))}
        rowd = _enrich_row_rep(rowd, order_rep_lookup)
        if not str(rowd.get("Rep") or "").strip():
            continue
        out.append(rowd)
    return out


# ─── Rep's own commission page (Client Portal, rep login) ─────────────────────

def _fmt_day(v: Any) -> str:
    """Sheet dates (serial numbers, 6/30/2026, 2026-06-30) -> 'YYYY-MM-DD'; '' when it isn't a date."""
    if v in (None, ""):
        return ""
    s = str(v).strip()
    try:
        n = float(s)
        if 20000 < n < 80000:
            from datetime import timedelta
            return (date(1899, 12, 30) + timedelta(days=int(n))).isoformat()
    except ValueError:
        pass
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s.split("T")[0] if fmt == "%Y-%m-%d" else s, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def rep_commission_rows(
    prod_rows: List[Dict[str, Any]],
    ledger_values: List[List[Any]],
    rep_name: str,
    rate: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Every commission line for one rep, one row per invoice (or per order that isn't invoiced yet).

    state: "paid"     the rep has been paid (the archive)
           "owed"     the customer paid, the rep hasn't been paid yet
           "invoiced" invoiced, waiting on the customer to pay
           "open"     not invoiced yet (the order is still being made): an estimate from the order's price
    Sales and commission come from the Commission Ledger (QuickBooks invoice less shipping) once invoiced.
    """
    rate = _commission_rate() if rate is None else rate
    pct = round(rate * 100.0, 2)
    want = str(rep_name or "").strip().lower()
    by_oid: Dict[str, Dict[str, Any]] = {}
    if len(ledger_values) >= 2:
        for r in ledger_values[1:]:
            pad = list(r or []) + [""] * len(LEDGER_HEADERS)
            rowd = {LEDGER_HEADERS[i]: pad[i] for i in range(len(LEDGER_HEADERS))}
            for oid in _parse_order_ids_from_cell(rowd.get("Order #s")):
                by_oid[str(oid).split(".")[0]] = rowd
    lines: List[Dict[str, Any]] = []
    for rowd in _dedupe_production_rows(prod_rows):
        rep = _rep_value_from_order_dict(rowd) or str(rowd.get("Sales Rep") or "").strip()
        if not rep or rep.strip().lower() != want:
            continue
        oid = str(rowd.get("Order #") or "").strip().split(".")[0]
        order = _sales_order_from_sheet(rowd, rep, rate, pct, {oid: by_oid[oid]} if oid in by_oid else {})
        order["orderId"] = oid
        led = by_oid.get(oid) or {}
        order["repPaidDate"] = _fmt_day(led.get("Rep paid date"))
        order["invoicePaidDate"] = _fmt_day(order.get("invoicePaidDate"))
        order["repPayDue"] = _fmt_day(order.get("repPayDue"))
        order["orderDate"] = _fmt_day(rowd.get("Date"))
        order["invoiceNum"] = str(order.get("invoiceNum") or "").split(".")[0]
        try:
            order["commissionPct"] = float(led.get("Commission %") or pct)
        except (TypeError, ValueError):
            order["commissionPct"] = pct
        lines.append(order)
    out_rows = []
    for g in group_dashboard_orders(lines):
        members = [x for x in lines if x["orderId"] in (g.get("orderIds") or [])]
        if _is_rep_paid_flag(g.get("repPaid")):
            state = "paid"
        elif _yn_flag(g.get("customerPaid")) == "Y":
            state = "owed"
        elif str(g.get("invoiceQboId") or g.get("invoiceNum") or "").strip():
            state = "invoiced"
        else:
            state = "open"
        out_rows.append({
            "key": _dashboard_group_key(g),
            "state": state,
            "company": g.get("company") or "",
            "invoiceNum": g.get("invoiceNum") or "",
            "orderIds": g.get("orderIds") or [],
            "designs": g.get("design") or "",
            "products": g.get("product") or "",
            "pieces": g.get("quantity") or 0,
            "sales": round(float(g.get("salesAmount") or 0), 2),
            "commission": round(float(g.get("commission") or 0), 2),
            "pct": g.get("commissionPct") or pct,
            "orderDate": min((m.get("orderDate") for m in members if m.get("orderDate")), default=""),
            "customerPaidDate": g.get("invoicePaidDate") or "",
            "payDue": g.get("repPayDue") or "",
            "paidDate": g.get("repPaidDate") or "",
            "estimate": state == "open",
        })
    key = lambda r: (r["paidDate"] or r["customerPaidDate"] or r["orderDate"] or "", r["invoiceNum"])
    order = {"owed": 0, "invoiced": 1, "open": 2}
    current = sorted(sorted([r for r in out_rows if r["state"] != "paid"], key=key, reverse=True), key=lambda r: order[r["state"]])
    archive = sorted([r for r in out_rows if r["state"] == "paid"], key=key, reverse=True)
    year = str(date.today().year)
    total = lambda rows: round(sum(r["commission"] for r in rows), 2)
    return {
        "rate": pct,
        "current": current,
        "archive": archive,
        "totals": {
            "owed": total([r for r in current if r["state"] == "owed"]),
            "coming": total([r for r in current if r["state"] in ("invoiced", "open")]),
            "paidThisYear": total([r for r in archive if (r["paidDate"] or "").startswith(year)]),
            "paidAllTime": total(archive),
        },
    }


def build_rep_commissions(service, spreadsheet_id: str, rep_name: str) -> Dict[str, Any]:
    _, prod_rows = read_production_order_rows(service, spreadsheet_id)
    _, ledger_vals = read_ledger_all(service, spreadsheet_id)
    return rep_commission_rows(prod_rows, ledger_vals, rep_name)
