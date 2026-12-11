"""Tiện ích dùng chung cho các router: template, flash, định dạng."""
from pathlib import Path

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import auth, timeutil
from .services import notify

BASE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


def money(v, nd=0):
    if v is None or v == "":
        return "–"
    try:
        return f"{float(v):,.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def usd(v):
    return "–" if v is None else "$" + money(v, 2)


templates.env.filters["vn"] = lambda v, fmt="%d/%m/%Y %H:%M": timeutil.from_utc(v, fmt)  # cột CURRENT_TIMESTAMP là UTC
templates.env.filters["money"] = money
templates.env.filters["usd"] = usd
templates.env.filters["vnd"] = lambda v: "–" if v is None or v == "" else money(v) + " ₫"  # giá trong CSDL là VNĐ


def flash(request: Request, msg: str, kind: str = "ok"):
    request.session.setdefault("flash", [])
    request.session["flash"] = request.session["flash"] + [[kind, msg]]


def render(request: Request, name: str, user=None, status_code=200, **ctx):
    msgs = request.session.pop("flash", [])
    eff = auth.effective_roles(user) if user else set()
    ctx.update(user=user, roles=auth.ROLES, flashes=msgs, urole=eff, has=lambda *r: bool(eff & set(r)),
               n_unread=notify.unread(user["id"]) if user else 0,
               show_dealer=bool(user) and auth.can_see_dealer_price(user))
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str):
    return RedirectResponse(url, status_code=303)
