"""The web app. Run with:  uvicorn monthend.web:app --port 8030

Pages so far: login, and the Amazon import page (paste screenshots one at a time,
review the stitch and tie-points, save as a charge batch).
"""
from __future__ import annotations

import logging
import re
import secrets
from calendar import monthrange
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import capture, chase, config, handled, reconcile
from .amazon_parse import MEDIA_TYPES, ParseError, parse_screenshot
from .auth import check_password
from .stitch import stitch

log = logging.getLogger("monthend")
HERE = Path(__file__).resolve().parent
MAX_IMAGE_BYTES = 15 * 1024 * 1024

# Tests swap in a fake; None means a real anthropic.Anthropic() per parse.
parser_client = None


def _secret() -> str:
    key = config.secret_key()
    if not key:
        log.warning("MONTHEND_SECRET_KEY not set: using a temporary key, "
                    "so logins end when the service restarts")
        key = secrets.token_hex(32)
    return key


app = FastAPI(title="Month-end", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=_secret(), same_site="strict",
                   max_age=30 * 24 * 3600, session_cookie="monthend")
templates = Jinja2Templates(directory=HERE / "templates")


class LoginRequired(Exception):
    pass


@app.exception_handler(LoginRequired)
def _to_login(request: Request, exc: LoginRequired):
    if request.method == "GET":
        return RedirectResponse("/login", status_code=303)
    return JSONResponse({"ok": False, "error": "Please log in again."}, status_code=401)


def require_login(request: Request) -> None:
    """Login is optional: with no MONTHEND_PASSWORD_HASH set, every page is open."""
    if config.password_hash() and not request.session.get("auth"):
        raise LoginRequired()


# --- helpers -------------------------------------------------------------------

def previous_month(today: Optional[date] = None) -> str:
    today = today or date.today()
    y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return f"{y:04d}-{m:02d}"


def _check_period(period: str) -> str:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period or ""):
        raise HTTPException(400, f"Bad month: {period!r}")
    return period


def _check_account(account: str) -> str:
    accounts = config.accounts()
    if not accounts:
        raise HTTPException(500, "MONTHEND_ACCOUNTS is not set in .env")
    if account not in accounts:
        raise HTTPException(400, f"Unknown account: {account!r}")
    return account


def _period_tuple(period: str) -> tuple[int, int]:
    y, m = period.split("-")
    return int(y), int(m)


def _flash(request: Request, kind: str, text: str) -> None:
    request.session.setdefault("flash", []).append([kind, text])


def _pop_flash(request: Request) -> list:
    return request.session.pop("flash", [])


# --- login ---------------------------------------------------------------------

@app.get("/login")
def login_page(request: Request):
    if not config.password_hash():
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {
        "configured": bool(config.password_hash()), "error": None})


@app.post("/login")
def login(request: Request, password: str = Form(...)):
    if config.password_hash() and check_password(password, config.password_hash()):
        request.session.clear()
        request.session["auth"] = True
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {
        "configured": bool(config.password_hash()), "error": "Wrong password."},
        status_code=401)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/")
def home(request: Request):
    require_login(request)
    return RedirectResponse("/import", status_code=303)


# --- Amazon import -------------------------------------------------------------

@app.get("/import")
def import_page(request: Request, period: Optional[str] = None,
                account: Optional[str] = None):
    require_login(request)
    accounts = config.accounts()
    period = _check_period(period or request.session.get("period") or previous_month())
    account = account or request.session.get("account") or (accounts[0] if accounts else "")
    account = _check_account(account)
    request.session["period"], request.session["account"] = period, account

    folder = capture.capture_dir(period, account)
    files = capture.pieces(folder)
    parsed, errors = [], []
    for n, f in enumerate(files, start=1):
        try:
            parsed.append(parse_screenshot(f, period=_period_tuple(period),
                                           client=parser_client))
        except Exception as e:           # one bad piece shouldn't hide the rest
            errors.append(f"Screenshot {n}: {e}")
            parsed.append([])
    result = stitch(parsed) if files else None

    y, m = _period_tuple(period)
    month_lo, month_hi = f"{period}-01", f"{period}-{monthrange(y, m)[1]:02d}"
    saved, db_error = [], None
    try:
        from .shoptracker import database
        saved = database.find_overlapping_batches(capture.SOURCE, account, month_lo, month_hi)
    except Exception as e:
        db_error = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__

    return templates.TemplateResponse(request, "import.html", {
        "login_enabled": bool(config.password_hash()), "nav": "import",
        "period": period, "account": account, "accounts": accounts,
        "files": files, "result": result, "errors": errors,
        "saved": saved, "db_error": db_error, "flash": _pop_flash(request),
        "net": sum(r.amount for r in result.usable) if result else 0,
    })


@app.post("/import/piece")
def add_piece(request: Request, period: str = Form(...), account: str = Form(...),
              file: UploadFile = File(...)):
    """Save one pasted screenshot and parse it (about 20 seconds the first time)."""
    require_login(request)
    period, account = _check_period(period), _check_account(account)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in MEDIA_TYPES:
        suffix = {v: k for k, v in MEDIA_TYPES.items()}.get(file.content_type or "", "")
    if suffix not in MEDIA_TYPES:
        return JSONResponse({"ok": False, "error": "That isn't an image."}, status_code=400)
    data = file.file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        return JSONResponse({"ok": False, "error": "Image too large."}, status_code=400)
    path = capture.save_piece(capture.capture_dir(period, account), data, suffix)
    try:
        rows = parse_screenshot(path, period=_period_tuple(period), client=parser_client)
    except (ParseError, Exception) as e:
        log.exception("parse failed for %s", path)
        return JSONResponse({"ok": False, "error": f"Saved, but couldn't read it: {e}"},
                            status_code=502)
    return JSONResponse({"ok": True, "piece": path.name, "rows": len(rows)})


@app.post("/import/remove-last")
def remove_last(request: Request, period: str = Form(...), account: str = Form(...)):
    require_login(request)
    period, account = _check_period(period), _check_account(account)
    removed = capture.remove_last_piece(capture.capture_dir(period, account))
    if removed:
        _flash(request, "info", f"Removed {removed.name}.")
    return RedirectResponse("/import", status_code=303)


@app.post("/import/commit")
def commit(request: Request, period: str = Form(...), account: str = Form(...),
           replace: bool = Form(False), note: str = Form("")):
    require_login(request)
    period, account = _check_period(period), _check_account(account)
    folder = capture.capture_dir(period, account)
    files = capture.pieces(folder)
    try:
        result = stitch([parse_screenshot(f, period=_period_tuple(period),
                                          client=parser_client) for f in files])
        out = capture.commit(result, account, period, piece_count=len(files),
                             replace=replace, note=note.strip() or None)
    except Exception as e:
        log.exception("commit failed")
        _flash(request, "error", f"Not saved: {e}")
        return RedirectResponse("/import", status_code=303)
    if out.conflicts:
        spans = ", ".join(f"#{b['id']} ({b['covered_from']} to {b['covered_to']})"
                          for b in out.conflicts)
        _flash(request, "conflict", f"{account}'s Amazon activity for these dates is "
                                    f"already saved: {spans}. Replace it?")
    else:
        msg = f"Saved {len(result.usable)} rows for {account} as batch #{out.batch_id}."
        if out.replaced:
            msg += f" Replaced batch {', '.join('#' + str(i) for i in out.replaced)}."
        _flash(request, "ok", msg)
    return RedirectResponse("/import", status_code=303)


@app.get("/files/{period}/{account}/{name}")
def piece_image(request: Request, period: str, account: str, name: str):
    require_login(request)
    period, account = _check_period(period), _check_account(account)
    if not re.fullmatch(r"piece-\d+\.(png|jpe?g|webp|gif)", name, re.I):
        raise HTTPException(404)
    path = capture.capture_dir(period, account) / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=300"})


# --- Chase statement -----------------------------------------------------------

def chase_dir(period: str) -> Path:
    return capture.month_dir(period) / "chase"


def chase_files(period: str) -> list[Path]:
    d = chase_dir(period)
    if not d.exists():
        return []
    return sorted((p for p in d.iterdir() if p.suffix.lower() in (".xlsx", ".csv")),
                  key=lambda p: p.stat().st_mtime)


@app.get("/chase")
def chase_page(request: Request, period: Optional[str] = None):
    require_login(request)
    period = _check_period(period or request.session.get("period") or previous_month())
    request.session["period"] = period
    files = chase_files(period)
    current, charges, error = (files[-1] if files else None), [], None
    if current:
        try:
            charges = chase.load(current)
        except Exception as e:
            error = str(e)
    sales = [c for c in charges if c.type.lower() == "sale"]
    amazon = [c for c in charges if c.vendor == "AMAZON"]
    return templates.TemplateResponse(request, "chase.html", {
        "login_enabled": bool(config.password_hash()), "nav": "chase",
        "period": period, "current": current, "older": files[:-1], "error": error,
        "charges": charges, "span": chase.statement_span(charges) if charges else None,
        "sales_total": sum(c.amount for c in sales),
        "amazon": amazon, "amazon_total": sum(c.amount for c in amazon),
        "flash": _pop_flash(request),
    })


@app.post("/chase")
def chase_upload(request: Request, period: str = Form(...), file: UploadFile = File(...)):
    require_login(request)
    period = _check_period(period)
    name = Path(file.filename or "").name
    suffix = Path(name).suffix.lower()
    if suffix not in (".xlsx", ".csv"):
        _flash(request, "error", "Please choose the .xlsx (or .csv) file downloaded from Chase.")
        return RedirectResponse(f"/chase?period={period}", status_code=303)
    data = file.file.read(MAX_IMAGE_BYTES + 1)
    d = chase_dir(period)
    d.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(name).stem)[:80] or "chase"
    dest = d / f"{safe}{suffix}"
    n = 2
    while dest.exists():
        dest = d / f"{safe} ({n}){suffix}"
        n += 1
    dest.write_bytes(data)
    try:
        charges = chase.load(dest)
    except Exception as e:
        dest.unlink()
        _flash(request, "error", f"Couldn't read that file: {e}")
        return RedirectResponse(f"/chase?period={period}", status_code=303)
    lo, hi = chase.statement_span(charges)
    _flash(request, "ok", f"Read {len(charges)} transactions, posted {lo} to {hi}.")
    if f"{lo:%Y-%m}" != period or f"{hi:%Y-%m}" != period:
        _flash(request, "warn", f"Those dates aren't all in {period}. Is this the right month's file?")
    return RedirectResponse(f"/chase?period={period}", status_code=303)


# --- Reconciliation ------------------------------------------------------------

@app.get("/reconcile")
def reconcile_page(request: Request, period: Optional[str] = None):
    require_login(request)
    period = _check_period(period or request.session.get("period") or previous_month())
    request.session["period"] = period
    ctx = {"login_enabled": bool(config.password_hash()), "nav": "reconcile",
           "period": period, "report": None, "error": None, "flash": _pop_flash(request),
           "T": reconcile.TITLES, "ATTENTION": reconcile.ATTENTION,
           "SET_ASIDE": reconcile.SET_ASIDE, "TIMING": reconcile.TIMING}
    files = chase_files(period)
    if not files:
        ctx["error"] = f"No Chase statement uploaded for {period} yet."
        return templates.TemplateResponse(request, "reconcile.html", ctx)
    try:
        charges = chase.load(files[-1])
        wallet, purchases, charged_ever = reconcile.load_inputs(period)
        ctx["report"] = reconcile.reconcile(period, charges, wallet, purchases,
                                            charged_ever, handled.all_marks())
        ctx["chase_file"] = files[-1].name
    except Exception as e:
        log.exception("reconcile failed")
        ctx["error"] = f"Couldn't build the comparison: {e}"
    return templates.TemplateResponse(request, "reconcile.html", ctx)


@app.post("/reconcile/handle")
def reconcile_handle(request: Request, period: str = Form(...), key: str = Form(...),
                     kind: str = Form(...), note: str = Form(""), undo: bool = Form(False)):
    require_login(request)
    period = _check_period(period)
    if kind not in reconcile.TITLES:
        raise HTTPException(400)
    if undo:
        handled.unmark(key)
    else:
        handled.mark(key, kind, note.strip() or None)
    return RedirectResponse(f"/reconcile?period={period}#{kind}", status_code=303)
