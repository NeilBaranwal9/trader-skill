#!/usr/bin/env python3
"""Order tickets and the decision log for trader-broker. Standard library only.

This tool never talks to a broker and never places anything. It does three
things around the one moment that matters, your yes:

  show      renders each proposed order as a plain-English ticket plus the
            exact JSON for your broker's MCP order tool: Zerodha Kite
            Connect (kite-mcp-server), DhanHQ or Angel One SmartAPI, from
            "broker" in trader/config.json. An order is READY only if
            trader-risk passed THIS exact order today (matched by
            fingerprint) and nobody has decided on it yet.
  approve   records your explicit yes for ONE order, with your reply word
            for word. It refuses "yes to all", "sure", "ok", a yes that
            names a different stock or amount, and any order that is not
            READY.
  decline   records a no.
  result    records what happened after the Allow once / Deny card:
            placed (with the broker's order id), denied, or failed.
  fill      adds a filled order to trader/portfolio.json as a tax lot.
  log       prints today's decisions.

    python3 ticket.py show                    # every order, READY or not
    python3 ticket.py show --index 1 --json   # one ticket as JSON
    python3 ticket.py approve --index 1 --reply "yes"
    python3 ticket.py result --index 1 --status placed --broker-id 2310...
    python3 ticket.py fill --symbol RELIANCE --side buy --qty 50 --price 2500
    python3 ticket.py log

Everything is written to trader/state/broker.json (append only).
"""

import argparse
import datetime
import hashlib
import json
import math
import os
import re
import sys
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import indian_commas, atomic_write_json

ORDER_FIELDS = ("symbol", "exchange", "side", "qty", "product", "type",
                "time_in_force", "limit_price", "security_id", "symboltoken",
                "broker_symbol", "notional")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
BROKERS = ("zerodha", "dhan", "angelone")
TIF_WORDS = {"day": "good for today", "ioc": "immediate or cancel"}
YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both",
               "batch", "each"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but",
               "maybe", "later", "hold", "unless", "if"}


class TicketError(Exception):
    pass


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TicketError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise TicketError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    atomic_write_json(path, data)


def now_iso():
    return datetime.datetime.now(IST).replace(microsecond=0).isoformat()


def config_fingerprint(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def finite(value, label, positive=False):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        raise TicketError("%s must be a finite number" % label)
    if isinstance(value, bool) or not math.isfinite(n) or (positive and n <= 0):
        raise TicketError("%s must be a finite%s number" % (label, " positive" if positive else ""))
    return n


def rec_day(rec):
    """The trading day a decision belongs to: its "date" (the --today it was
    made under), else the day of "at"."""
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


# ---------------------------------------------------------------- the order

def fingerprint(order):
    """Same function as trader-risk/check.py: identifies the exact order."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def normalize(order):
    """Fill the defaults an Indian broker payload needs: exchange NSE,
    product CNC (delivery), type market, validity day."""
    o = dict(order)
    o["symbol"] = str(o.get("symbol") or "").strip().upper().removesuffix("-EQ")
    o["exchange"] = str(o.get("exchange", "NSE")).strip().upper()
    o["side"] = str(o.get("side", "")).strip().lower()
    o["product"] = str(o.get("product", "CNC")).strip().upper()
    o["type"] = str(o.get("type", "market")).strip().lower()
    o["time_in_force"] = str(o.get("time_in_force", "day")).strip().lower()
    return o


def _qty_int(o):
    q = finite(o.get("qty", 0), "qty")
    if abs(q - round(q)) > 1e-9 or q < 1:
        raise TicketError("qty %r is not a whole number of shares (NSE/BSE sell "
                          "whole equity shares only)" % o.get("qty"))
    return int(round(q))


def tool_input(order, broker="zerodha", cfg=None, require_complete=False):
    """The exact arguments for the broker's place-order tool.

    zerodha   kite-mcp-server / Kite Connect place_order
    dhan     DhanHQ place_order (securityId comes from Dhan's instrument
              master; the placeholder marks where it goes)
    angelone  SmartAPI placeOrder (symboltoken comes from SmartAPI's
              instrument master)"""
    o = normalize(order)
    cfg = cfg or {}
    if broker not in BROKERS:
        raise TicketError("unknown broker %r" % broker)
    if o.get("notional") is not None:
        raise TicketError("notional orders are unsupported; give whole-share qty")
    if not re.fullmatch(r"[A-Z0-9&][A-Z0-9&\-]{0,19}", o["symbol"]):
        raise TicketError("invalid NSE/BSE equity symbol")
    if o["exchange"] not in ("NSE", "BSE") or o["side"] not in ("buy", "sell"):
        raise TicketError("invalid equity exchange or order side")
    if o["product"] not in ("CNC", "MIS") or o["type"] not in ("market", "limit") or o["time_in_force"] not in ("day", "ioc"):
        raise TicketError("unsupported equity product, order type or validity")
    q = _qty_int(o)
    side = o["side"].upper()
    if o["type"] == "limit":
        price = finite(o.get("limit_price"), "limit_price", positive=True)
    else:
        price = 0
    if broker == "dhan":
        security_id = o.get("security_id")
        client_id = cfg.get("dhan_client_id")
        if require_complete and (not re.fullmatch(r"\d+", str(security_id or "")) or not client_id):
            raise TicketError("resolve security_id from Dhan's instrument master and set dhan_client_id before approval")
        return {"dhanClientId": str(client_id) if client_id else None,
                "transactionType": side,
                "exchangeSegment": "%s_EQ" % o["exchange"],
                "productType": {"CNC": "CNC", "MIS": "INTRADAY"}[o["product"]],
                "securityId": str(security_id) if security_id else None,
                "orderType": o["type"].upper(),
                "validity": o["time_in_force"].upper(),
                "price": price,
                "quantity": q}
    if broker == "angelone":
        token = o.get("symboltoken")
        broker_symbol = o.get("broker_symbol") or (o["symbol"] + "-EQ" if o["exchange"] == "NSE" else None)
        if require_complete and (not re.fullmatch(r"\d+", str(token or "")) or not broker_symbol):
            raise TicketError("resolve symboltoken and broker_symbol from SmartAPI's instrument master before approval")
        return {"variety": "NORMAL",
                "tradingsymbol": broker_symbol,
                "symboltoken": str(token) if token else None,
                "exchange": o["exchange"],
                "transactiontype": side,
                "ordertype": o["type"].upper(),
                "producttype": {"CNC": "DELIVERY", "MIS": "INTRADAY"}[o["product"]],
                "duration": o["time_in_force"].upper(),
                "price": str(price),
                "quantity": q,
                "squareoff": "0",
                "stoploss": "0"}
    return {"exchange": o["exchange"],
            "tradingsymbol": o["symbol"],
            "transaction_type": side,
            "quantity": q,
            "product": o["product"],
            "order_type": o["type"].upper(),
            "validity": o["time_in_force"].upper(),
            "price": price,
            "variety": "regular"}


def _money(v):
    f = float(v)
    return "\u20b9" + indian_commas(f, paise=True)


def plain(order):
    """BUY 50 shares of RELIANCE on NSE, CNC (delivery), market order, good for today"""
    o = normalize(order)
    q = o.get("qty", "?")
    what = "%s share%s of %s on %s, %s (delivery)" % (
        q, "" if str(q) == "1" else "s", o["symbol"], o["exchange"], o["product"])
    if o["type"] == "limit":
        how = "limit order at %s" % _money(o.get("limit_price"))
    else:
        how = "%s order" % o["type"]
    tif = TIF_WORDS.get(o["time_in_force"], o["time_in_force"])
    return "%s %s, %s, %s" % (o["side"].upper(), what, how, tif)


def amount_numbers(order):
    nums = []
    for k in ("qty", "limit_price"):
        if order.get(k) is not None:
            try:
                nums.append(float(order[k]))
            except (TypeError, ValueError):
                pass
    return nums


def parse_yes(reply, order, batch_symbols=()):
    """Is this reply an explicit yes for THIS one order? Returns (ok, why)."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    sym = normalize(order)["symbol"]
    tokens = set(re.findall(r"[A-Z][A-Z0-9&.\-]{0,10}", raw.upper()))
    others = {str(s).upper().replace("-EQ", "") for s in batch_symbols} - {sym}
    named = tokens & others
    if named:
        return False, "the reply names %s, but this order is for %s" % (
            ", ".join(sorted(named)), sym)
    generic = {"yes", "y", "please", "place", "it", "buy", "sell", "shares", "share",
               "of", "at", "for", "the", "this", "order", "proceed", "confirm", "confirmed",
               "qty", "quantity", "price", "rs", "inr", "rupees", "on", "nse", "bse"}
    mentioned = re.findall(r"[A-Z0-9][A-Z0-9&.\-]*", raw.upper())
    unknown = [word for word in mentioned if word.lower().rstrip(".") not in generic
               and word.rstrip(".") != sym and not re.fullmatch(r"\d+(?:\.\d+)?\.?", word)]
    if unknown:
        return False, "the reply includes a different symbol or unclear wording: %s" % ", ".join(unknown)
    share_amount = re.search(r"(-?\d[\d,]*(?:\.\d+)?)\s+shares?\b", raw, re.I)
    if share_amount and float(share_amount[1].replace(",", "")) != _qty_int(order):
        return False, "the share quantity in the reply differs from this ticket"
    amount_text = re.sub(r"(?<![A-Z0-9&])" + re.escape(sym) + r"(?![A-Z0-9&])", "", raw, flags=re.I)
    nums = [float(n.replace(",", "")) for n in re.findall(r"-?\d[\d,]*(?:\.\d+)?", amount_text)]
    if nums:
        want = amount_numbers(order)
        if not all(any(abs(n - w) < 0.005 for w in want) for n in nums):
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(str(n) for n in nums), plain(order))
    side_words = set(words) & {"buy", "sell"}
    if side_words and side_words != {normalize(order)["side"]}:
        return False, "the reply names a different order side"
    venue_words = set(words) & {"nse", "bse"}
    if venue_words and venue_words != {normalize(order)["exchange"].lower()}:
        return False, "the reply names a different exchange"
    return True, "explicit yes for %s" % plain(order)


# ---------------------------------------------------------------- state

def load_state(path):
    state = read_json(path, "broker state", required=False) or {"orders": []}
    if not isinstance(state, dict) or not isinstance(state.get("orders", []), list) or any(not isinstance(r, dict) for r in state.get("orders", [])):
        raise TicketError("broker state must contain an orders list of records")
    return state


def latest(state, fp, today):
    """The latest decision recorded today for this fingerprint, or None."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("fingerprint") == fp and rec_day(rec) == today:
            found = rec
    return found


def risk_verdict(risk, fp, today):
    if not risk:
        return None, "trader-risk has not checked these orders (run check.py)"
    if risk.get("date") != today:
        return None, "the risk check is from %s, not today; run check.py again" % risk.get("date")
    matches = [r for r in risk.get("results", []) if r.get("fingerprint") == fp]
    if len(matches) > 1:
        return None, "duplicate exact orders in the risk batch; remove the duplicate and check again"
    for r in matches:
        if r.get("fingerprint") == fp:
            return r, None
    return None, "this exact order was not in the last risk check (it changed or is new); run check.py again"


def status_of(order, risk, state, today, cfg=None):
    """(ready, label, risk_result)"""
    fp = fingerprint(order)
    rv, why = risk_verdict(risk, fp, today)
    if rv is None:
        return False, "NOT READY: " + why, None
    if rv.get("verdict") != "PASS":
        return False, "BLOCKED by trader-risk: " + "; ".join(rv.get("reasons", [])), rv
    rec = latest(state, fp, today)
    if rec:
        st = rec.get("status")
        if st == "approved":
            return False, "APPROVED by you at %s, waiting for the broker call" % rec.get("at"), rv
        return False, "DONE: %s at %s" % (st, rec.get("at")), rv
    if cfg is not None:
        if risk.get("config_fingerprint") != config_fingerprint(cfg):
            return False, "NOT READY: config changed or the risk check is missing its config fingerprint; check again", rv
        for snapshot in risk.get("inputs", {}).values():
            path = snapshot.get("path")
            digest = None
            if path and os.path.isfile(path):
                with open(path, "rb") as fh:
                    digest = hashlib.sha256(fh.read()).hexdigest()
            if digest != snapshot.get("sha256"):
                return False, "NOT READY: portfolio or prices changed since the risk check; check again", rv
        if not cfg.get("paper", True):
            if today != datetime.datetime.now(IST).date().isoformat():
                return False, "NOT READY: live orders require today's actual IST date", rv
            try:
                checked = datetime.datetime.fromisoformat(risk["checked_at"])
                age = (datetime.datetime.now(IST) - checked).total_seconds() / 60
                maximum = finite(cfg.get("risk_max_age_minutes", 15), "risk_max_age_minutes", positive=True)
                if checked.tzinfo is None or not 0 <= age <= maximum:
                    raise ValueError("stale")
                expires = datetime.datetime.fromisoformat(rv["quotes_expire_at"])
                if expires.tzinfo is None or datetime.datetime.now(IST) > expires:
                    raise ValueError("source quotes have expired")
            except (KeyError, ValueError, TypeError):
                return False, "NOT READY: live risk check is missing a timezone or is stale; refresh quotes and check again", rv
    for dependency in rv.get("requires_filled", []):
        prior = latest(state, dependency, today)
        if not prior or not prior.get("fill_complete"):
            return False, "NOT READY: earlier orders in this risk batch must fill first, or rerun risk against the current portfolio", rv
    for pending in state.get("orders", []):
        if pending.get("status") == "approved" and rec_day(pending) == today:
            last = latest(state, pending.get("fingerprint"), today)
            if last and last.get("status") == "approved":
                return False, "NOT READY: resolve the already approved ticket before another order", rv
    return True, "READY: trader-risk PASS, waiting for your yes", rv


# ---------------------------------------------------------------- rendering

BROKER_TOOLS = {"zerodha": "place_order (kite-mcp-server)",
                "dhan": "place_order (DhanHQ MCP)",
                "angelone": "placeOrder (SmartAPI MCP)"}


def render(order, idx, total, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today, cfg)
    broker = str(cfg.get("broker", "zerodha")).lower()
    paper = cfg.get("paper", True)
    acct = "PAPER account" if paper else "LIVE ACCOUNT, REAL MONEY"
    lines = ["ORDER %d of %d, %s, %s" % (idx, total, acct, broker),
             "  " + plain(order)]
    if order.get("why"):
        lines.append("  why: " + order["why"])
    lines.append("  " + label)
    for w in (rv or {}).get("warnings", []):
        lines.append("  note: " + w)
    try:
        payload = tool_input(order, broker, cfg, require_complete=not paper)
    except TicketError as exc:
        payload = None
        ready = False
        lines.append("  NOT READY: %s" % exc)
    lines.append("  PAPER preview only; no broker tool may be called:" if paper else
                 "  Broker payload for review:")
    for l in json.dumps(payload, indent=2).splitlines():
        lines.append("    " + l)
    if ready:
        lines.append("  Reply \"yes\" to %s this one order, or \"no\" to skip it." % ("simulate" if paper else "place"))
        if not paper:
            lines.append("  The broker tool's approval control, when available, is a separate final confirmation.")
    return "\n".join(lines), ready


def ticket_json(order, idx, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today, cfg)
    broker = str(cfg.get("broker", "zerodha")).lower()
    paper = cfg.get("paper", True)
    try:
        payload = tool_input(order, broker, cfg, require_complete=not paper)
    except TicketError as exc:
        ready, label, payload = False, "NOT READY: %s" % exc, None
    return {"index": idx, "ready": ready, "status": label, "plain": plain(order),
            "fingerprint": fingerprint(order), "paper": bool(cfg.get("paper", True)),
            "broker": broker, "tool": None if paper else BROKER_TOOLS.get(broker),
            "executable": bool(ready and not paper),
            "tool_input": payload, "why": order.get("why", "")}


# ---------------------------------------------------------------- fills -> lots

def apply_fill(portfolio_path, cfg, symbol, side, qty, price, date, fill_id=None):
    """Record a filled order in trader/portfolio.json (a lot for a buy, FIFO
    for a sell). Demat fills are whole shares."""
    side = str(side).lower()
    if side not in ("buy", "sell"):
        raise TicketError("fill side must be buy or sell")
    try:
        datetime.date.fromisoformat(date)
    except (TypeError, ValueError):
        raise TicketError("fill date must be YYYY-MM-DD")
    symbol = str(symbol).strip().upper().removesuffix(".NS").removesuffix(".BO").removesuffix("-EQ")
    if not re.fullmatch(r"[A-Z0-9&][A-Z0-9&\-]{0,19}", symbol):
        raise TicketError("invalid fill symbol")
    qty = _qty_int({"qty": qty})
    price = finite(price, "fill price", positive=True)
    fill = {"symbol": symbol, "side": side, "qty": qty, "price": price, "date": date}
    pf = read_json(portfolio_path, "portfolio", required=False)
    if pf is None:
        budget = finite(cfg.get("budget"), "budget", positive=True)
        if not budget:
            raise TicketError("no %s yet and no budget in the config to start it from"
                               % portfolio_path)
        pf = {"cash": float(budget), "positions": []}
    if not isinstance(pf, dict) or not isinstance(pf.get("positions", []), list):
        raise TicketError("portfolio must contain cash and a positions list")
    cash = finite(pf.get("cash"), "portfolio cash")
    if fill_id is not None:
        fill_id = str(fill_id).strip()
        if not fill_id:
            raise TicketError("fill_id must not be empty")
        previous = pf.get("recorded_fills", {}).get(fill_id)
        if previous:
            if previous != fill:
                raise TicketError("fill_id already identifies a different fill")
            return pf
    cost = round(qty * price, 2)
    if not math.isfinite(cost):
        raise TicketError("fill value overflows the supported numeric range")
    pos = None
    for p in pf.setdefault("positions", []):
        if str(p.get("ticker", "")).upper().removesuffix(".NS").removesuffix(".BO") == symbol:
            if pos is not None:
                raise TicketError("duplicate portfolio positions for %s" % symbol)
            pos = p
    if pos is not None:
        held = finite(pos.get("shares"), "held shares")
        if held < 0 or not held.is_integer():
            raise TicketError("held shares must be nonnegative whole shares")
        for lot in pos.get("lots", []):
            n = finite(lot.get("shares"), "lot shares", positive=True)
            basis = finite(lot.get("cost"), "lot cost")
            if not n.is_integer() or basis < 0:
                raise TicketError("lot shares/cost are invalid")
        lot_total = sum(float(lot["shares"]) for lot in pos.get("lots", []))
        if lot_total != held:
            raise TicketError("tax lots do not reconcile with held shares for %s" % symbol)
    if side == "buy":
        if cash + 0.005 < cost:
            raise TicketError("fill exceeds recorded cash; reconcile the portfolio before recording it")
        if pos is None:
            pos = {"ticker": symbol, "shares": 0, "lots": []}
            pf["positions"].append(pos)
        lots = pos.setdefault("lots", [])
        lots.append({"id": "%s-%s" % (symbol, uuid.uuid4().hex[:12]), "date": date,
                     "shares": qty, "cost": cost})
        pos["shares"] = round(float(pos.get("shares", 0)) + qty, 6)
        pf["cash"] = round(cash - cost, 2)
    else:
        if pos is None or float(pos.get("shares", 0)) + 1e-9 < qty:
            raise TicketError("cannot record selling %s %s: the portfolio holds %s"
                              % (qty, symbol, pos.get("shares", 0) if pos else 0))
        left = float(qty)
        for lot in sorted(pos.get("lots", []), key=lambda l: l.get("date", "")):
            if left <= 1e-9:
                break
            take = min(left, float(lot["shares"]))
            per = float(lot["cost"]) / float(lot["shares"]) if float(lot["shares"]) else 0
            lot["cost"] = round(float(lot["cost"]) - per * take, 2)
            lot["shares"] = round(float(lot["shares"]) - take, 6)
            left -= take
        pos["lots"] = [l for l in pos.get("lots", []) if float(l["shares"]) > 1e-9]
        pos["shares"] = round(float(pos["shares"]) - qty, 6)
        if pos["shares"] <= 1e-9:
            pf["positions"].remove(pos)
        pf["cash"] = round(cash + cost, 2)
    if fill_id is not None:
        pf.setdefault("recorded_fills", {})[fill_id] = fill
    write_json(portfolio_path, pf)
    return pf


# ---------------------------------------------------------------- commands

def _load(a):
    doc = read_json(a.orders, "orders file (run trader-budget, trader-rebalance or trader-tax first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders or any(not isinstance(o, dict) for o in orders):
        raise TicketError("no orders in %s" % a.orders)
    cfg = read_json(a.config, "config", required=False) or {}
    if not isinstance(cfg, dict) or not isinstance(cfg.get("paper", True), bool):
        raise TicketError("config must be an object and paper must be true or false")
    risk = read_json(a.risk, "risk check", required=False)
    state = load_state(a.state)
    today = a.today or datetime.datetime.now(IST).date().isoformat()
    return orders, cfg, risk, state, today


def _pick(orders, index):
    if index is None:
        raise TicketError("say which order: --index N")
    if not 1 <= index <= len(orders):
        raise TicketError("there is no order %d (there are %d)" % (index, len(orders)))
    return orders[index - 1]


def cmd_show(a):
    orders, cfg, risk, state, today = _load(a)
    picks = [(a.index, _pick(orders, a.index))] if a.index else list(enumerate(orders, 1))
    if a.json:
        out = [ticket_json(o, i, cfg, risk, state, today) for i, o in picks]
        print(json.dumps(out[0] if a.index else out, indent=2))
        return 0 if any(t["ready"] for t in out) else 1
    blocks, any_ready = [], False
    for i, o in picks:
        text, ready = render(o, i, len(orders), cfg, risk, state, today)
        blocks.append(text)
        any_ready = any_ready or ready
    print("\n\n".join(blocks))
    print("\nOne order at a time: a yes covers one ticket, never the batch. Education "
          "and tooling, not financial advice.")
    return 0 if any_ready else 1


def cmd_approve(a):
    orders, cfg, risk, state, today = _load(a)
    order = _pick(orders, a.index)
    ready, label, rv = status_of(order, risk, state, today, cfg)
    if not ready:
        raise TicketError("order %d is not ready: %s" % (a.index, label))
    ok, why = parse_yes(a.reply, order, [o.get("symbol", "") for o in orders])
    if not ok:
        print("Not recorded: %s. Ask the user again with the ticket for order %d."
              % (why, a.index))
        return 1
    broker = str(cfg.get("broker", "zerodha")).lower()
    paper = cfg.get("paper", True)
    payload = tool_input(order, broker, cfg, require_complete=not paper)
    rec = {"at": now_iso(), "date": today, "index": a.index,
           "fingerprint": fingerprint(order),
           "symbol": normalize(order)["symbol"], "side": normalize(order)["side"],
           "plain": plain(order), "status": "approved", "reply": a.reply,
           "paper": paper, "broker": broker, "config_fingerprint": config_fingerprint(cfg),
           "portfolio_path": risk.get("inputs", {}).get("portfolio", {}).get("path")}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded your yes for order %d: %s." % (a.index, plain(order)))
    if paper:
        print("PAPER approval only. No broker tool may be called. Record a local simulation with "
              "ticket.py result --index %d --status simulated and explicit fill values." % a.index)
    else:
        print("Approved live payload for %s:" % BROKER_TOOLS[broker])
        print(json.dumps(payload, indent=2))
        print("Use the broker tool's approval control when available. Record its response with "
              "ticket.py result --index %d --status placed|denied|failed. An order ID is not a fill." % a.index)
    return 0


def cmd_decline(a):
    orders, cfg, risk, state, today = _load(a)
    order = _pick(orders, a.index)
    rec = {"at": now_iso(), "date": today, "index": a.index,
           "fingerprint": fingerprint(order),
           "symbol": normalize(order)["symbol"], "side": order.get("side"),
           "plain": plain(order), "status": "declined", "reply": a.reply or "no"}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded: you said no to order %d (%s). Nothing was sent."
          % (a.index, plain(order)))
    return 0


def cmd_result(a):
    orders, cfg, risk, state, today = _load(a)
    order = _pick(orders, a.index)
    fp = fingerprint(order)
    rec = latest(state, fp, today)
    if not rec or rec.get("status") != "approved":
        raise TicketError("order %d has no yes recorded today; a result can only "
                          "follow an approval" % a.index)
    if rec.get("paper") != cfg.get("paper", True) or rec.get("config_fingerprint") != config_fingerprint(cfg):
        raise TicketError("execution config changed after approval; reconcile the approved ticket before recording a result")
    if a.status == "placed" and rec.get("paper", True):
        raise TicketError("paper approval cannot be recorded as a live placed order; use simulated")
    if a.status == "simulated" and not rec.get("paper", True):
        raise TicketError("live approval cannot be recorded as simulated")
    if a.status == "placed" and not a.broker_id:
        raise TicketError("placed requires the broker's order ID; it does not imply a fill")
    if bool(a.filled_qty) != bool(a.filled_price):
        raise TicketError("filled-qty and filled-price must be supplied together")
    if a.filled_qty and a.status not in ("placed", "simulated"):
        raise TicketError("only a placed or simulated result may include a fill")
    if a.filled_qty and rec.get("portfolio_path") and os.path.abspath(a.portfolio) != rec["portfolio_path"]:
        raise TicketError("fill portfolio differs from the account used by the risk check")
    if a.status == "simulated" and not a.filled_qty:
        raise TicketError("a simulation requires explicit filled-qty and filled-price")
    new = {"at": now_iso(), "date": today, "index": a.index, "fingerprint": fp,
           "symbol": rec["symbol"], "side": rec["side"], "plain": rec["plain"],
           "status": a.status, "paper": rec.get("paper", True), "fill_complete": False,
           "ordered_qty": _qty_int(order), "filled_qty": 0,
           "portfolio_path": rec.get("portfolio_path")}
    if a.broker_id:
        new["broker_order_id"] = a.broker_id
    if a.note:
        new["note"] = a.note
    if a.status in ("placed", "simulated") and a.filled_qty and a.filled_price:
        filled_qty = _qty_int({"qty": a.filled_qty})
        if filled_qty > _qty_int(order):
            raise TicketError("filled quantity exceeds the approved order quantity")
        fill_id = "result:%s:%s:%s:%s" % (a.status, a.broker_id or fp, today, filled_qty)
        apply_fill(a.portfolio, cfg, rec["symbol"], rec["side"], a.filled_qty,
                   a.filled_price, today, fill_id=fill_id)
        new["fill_complete"] = filled_qty == _qty_int(order)
        new["filled_qty"] = filled_qty
        print("Added the fill to %s." % a.portfolio)
    elif a.status == "placed":
        print("When it fills, record it for trader-tax: ticket.py fill --symbol %s "
              "--side %s --qty Q --price P --fill-id EXECUTION_ID" % (rec["symbol"], rec["side"]))
    state["orders"].append(new)
    write_json(a.state, state)
    print("Recorded order %d as %s." % (a.index, a.status))
    return 0


def cmd_fill(a):
    cfg = read_json(a.config, "config", required=False) or {}
    date = a.date or datetime.datetime.now(IST).date().isoformat()
    state, update = None, None
    if a.broker_id:
        state = load_state(a.state)
        matches = [r for r in state.get("orders", []) if r.get("broker_order_id") == a.broker_id]
        if not matches or matches[-1].get("status") != "placed":
            raise TicketError("broker ID has no placed order to reconcile")
        last = matches[-1]
        if last.get("portfolio_path") and os.path.abspath(a.portfolio) != last["portfolio_path"]:
            raise TicketError("fill portfolio differs from the placed order's account")
        symbol = str(a.symbol).upper().removesuffix(".NS").removesuffix(".BO").removesuffix("-EQ")
        if last.get("symbol") != symbol or last.get("side") != a.side:
            raise TicketError("fill symbol/side differs from the placed order")
        if a.fill_id not in last.get("fill_ids", []):
            count = last.get("filled_qty", 0) + _qty_int({"qty": a.qty})
            if count > last.get("ordered_qty", 0):
                raise TicketError("cumulative fills exceed the placed order quantity")
            update = dict(last, at=now_iso(), filled_qty=count,
                          fill_complete=count == last["ordered_qty"],
                          fill_ids=last.get("fill_ids", []) + [a.fill_id])
    pf = apply_fill(a.portfolio, cfg, a.symbol, a.side, a.qty, a.price, date, fill_id=a.fill_id)
    if update is not None:
        state["orders"].append(update)
        write_json(a.state, state)
    print("Recorded %s %s %s at %s on %s. Cash now %s."
          % (a.side, _qty_clean(a.qty), a.symbol.upper().replace(".NS", ""),
             _money(a.price), date, _money(pf["cash"])))
    return 0


def _qty_clean(q):
    f = float(q)
    return str(int(round(f))) if abs(f - round(f)) < 1e-9 else str(f)


def cmd_log(a):
    state = load_state(a.state)
    today = a.today or datetime.datetime.now(IST).date().isoformat()
    rows = [r for r in state.get("orders", []) if a.all or rec_day(r) == today]
    if not rows:
        print("No decisions recorded%s." % ("" if a.all else " today"))
        return 1
    for r in rows:
        extra = (" id " + r["broker_order_id"]) if r.get("broker_order_id") else ""
        reply = (' reply "%s"' % r["reply"]) if r.get("reply") and r["status"] in ("approved", "declined") else ""
        print("%s  #%s %-9s %s%s%s" % (r.get("at"), r.get("index"), r.get("status"),
                                       r.get("plain"), reply, extra))
    placed = len({r.get("broker_order_id") or r.get("fingerprint") or i
                  for i, r in enumerate(rows) if r.get("status") == "placed"})
    print("%d placed%s." % (placed, "" if a.all else " today"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Order tickets and your yes (trader-broker). "
                                             "Never places orders.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--orders", default="trader/orders.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--risk", default="trader/state/risk.json")
        p.add_argument("--state", default="trader/state/broker.json")
        p.add_argument("--today", help="YYYY-MM-DD (default: today)")

    p = sub.add_parser("show", help="render the tickets")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve", help="record the user's explicit yes for one order")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the user's reply, word for word")
    p = sub.add_parser("decline", help="record a no")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply")
    p = sub.add_parser("result", help="record what happened after the Allow once / Deny card")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--status", required=True, choices=["placed", "simulated", "denied", "failed"])
    p.add_argument("--broker-id")
    p.add_argument("--note")
    p.add_argument("--filled-qty")
    p.add_argument("--filled-price")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p = sub.add_parser("fill", help="add a filled order to trader/portfolio.json")
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument("--qty", required=True, help="whole shares")
    p.add_argument("--price", required=True)
    p.add_argument("--fill-id", required=True, help="unique broker execution ID; repeated imports are idempotent")
    p.add_argument("--broker-id", help="placed order to reconcile with this execution")
    p.add_argument("--state", default="trader/state/broker.json")
    p.add_argument("--date")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--config", default="trader/config.json")
    p = sub.add_parser("log", help="today's decisions")
    p.add_argument("--state", default="trader/state/broker.json")
    p.add_argument("--today")
    p.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline,
                "result": cmd_result, "fill": cmd_fill, "log": cmd_log}[a.cmd](a)
    except (TicketError, ValueError, TypeError, KeyError, OSError) as e:
        print("ticket.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
