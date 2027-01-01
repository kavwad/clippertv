"""Settings routes for managing Clipper cards and preferences."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from clippertv.config import LOCAL_TZ, EnvConfig
from clippertv.data.db import Database, read_all
from clippertv.data.models import NEVER_MEMBER, ClipperCard, User
from clippertv.data.user_store import HandleError, Sharing, UserStore
from clippertv.derive.background import request_rebuild
from clippertv.ingest.bankcard import (
    MAX_BYTES,
    BankStoreResult,
    NotBankCardCsv,
    due_for_upload,
    last_month,
    month_start,
    parse_bankcard_csv,
    store_bank_rides,
)
from clippertv.ingest.clipper import ClipperUnavailable, validate_and_discover
from clippertv.ingest.lyft_bike import (
    DOWNLOAD_FILE,
    MAX_CSV_BYTES,
    DownloadError,
    parse_download_csv,
    store_download,
)
from clippertv.ingest.tap import TapAddress, renew_token, tap_address, tap_address_read
from clippertv.mail.store import SWITCHES, set_switch, settings_read
from clippertv.scheduler.first_import import request_first_import
from clippertv.scheduler.service import REAUTH_AFTER_FAILURES
from clippertv.web.auth import all_cards, require_auth
from clippertv.web.auth_routes import ACCESS_LOGOUT_PATH
from clippertv.web.clipper_limit import LoginLimiter, get_login_limiter
from clippertv.web.deps import get_db, get_user_store
from clippertv.web.race_routes import own_race_url, race_url
from clippertv.web.routes import catch_up_state, import_state
from clippertv.web.templating import local_date, make_templates

_TOO_MANY = (
    "ClipperTV has signed in to Clipper too many times in the past hour."
    " Please try again in an hour."
)

router = APIRouter(prefix="/settings")
templates = make_templates()


@router.get("", response_class=HTMLResponse)
def settings_page(
    request: Request,
    user: User = Depends(require_auth),
    cards: list[ClipperCard] = Depends(all_cards),
    store: UserStore = Depends(get_user_store),
    db: Database = Depends(get_db),
):
    """Render settings page with user's clipper cards.

    Everything it shows is read in one round trip to the database.
    """
    bank_rides, lyft_rides, tap, mail, shares, people = read_all(
        db,
        store.bank_card_rides_read(user.id),
        store.lyft_rides_read(user.id),
        tap_address_read(user.id),
        settings_read(user.id),
        *store.sharing_reads(user),
    )
    creds = store.decrypt_user_credentials(user)
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "user": user,
            "clipper_email": creds["username"] if creds else None,
            "cards": cards,
            **_bank_context(cards, bank_rides),
            "lyft_rides": lyft_rides,
            "switches": SWITCHES,
            "emails_off": mail.off,
            "emails_url": "/settings/emails",
            # Made on the first visit.
            **_tap_context(tap or tap_address(db, user.id)),
            **_sharing_context(user, store.sharing_from(user, shares, people)),
        },
    )


def _sharing_context(user: User, sharing: Sharing) -> dict:
    return {
        "race_url": own_race_url(user),
        "race_prefix": race_url("").split("://")[-1],
        "incoming": sharing.incoming,
        "outgoing": sharing.outgoing,
        "links": sharing.links,
    }


def _render_sharing(request: Request, store: UserStore, user: User):
    return templates.TemplateResponse(
        request,
        "partials/sharing.html",
        {
            "user": user,
            **_sharing_context(user, store.get_sharing(user)),
        },
    )


@router.post("/name", response_class=HTMLResponse)
def save_name(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    name: str = Form(""),
):
    """Save the first name friends see, and update what else on the page uses it."""
    renamed = store.set_first_name(user, name)
    saved = store.get_user_by_id(user.id) or user
    return templates.TemplateResponse(
        request,
        "partials/name_saved.html",
        {
            "user": saved,
            "renamed": renamed,
            "first_time": saved.name and not user.name,
            **(_sharing_context(saved, store.get_sharing(saved)) if renamed else {}),
        },
    )


@router.post("/emails")
def set_email(
    user: User = Depends(require_auth),
    db: Database = Depends(get_db),
    kind: str = Form(..., max_length=20),
    on: bool = Form(False),
) -> Response:
    """Turn one kind of email on or off."""
    if kind not in SWITCHES:
        return Response("No such email", status_code=404)
    set_switch(db, user.id, kind, on)
    return Response(status_code=204)


@router.post("/sharing/link", response_class=HTMLResponse)
def save_race_link(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    handle: str = Form(""),
):
    """Choose the name in the rider's race link."""
    try:
        if not handle.strip():
            raise HandleError("Enter a name for your link.")
        store.set_handle(user.id, handle)
    except HandleError as e:
        return templates.TemplateResponse(
            request,
            "partials/sharing.html",
            {
                "user": user,
                **_sharing_context(user, store.get_sharing(user)),
                "handle_error": str(e),
                "handle_tried": handle.strip()[:40],
            },
        )
    return _render_sharing(request, store, store.get_user_by_id(user.id) or user)


@router.get("/sharing", response_class=HTMLResponse)
def sharing(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """The friends section as it stands (Cancel, while editing the link)."""
    return _render_sharing(request, store, user)


@router.post("/sharing/link/off", response_class=HTMLResponse)
def turn_race_link_off(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Turn the race link off. Friends already added stay."""
    store.set_handle(user.id, "")
    return _render_sharing(request, store, store.get_user_by_id(user.id) or user)


@router.post("/sharing/link/on", response_class=HTMLResponse)
def turn_race_link_on(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Give a rider whose link is off a new one, named for their first name."""
    if not user.handle:
        store.claim_handle(user.id, user.name or "")
    return _render_sharing(request, store, store.get_user_by_id(user.id) or user)


@router.post("/sharing/names", response_class=HTMLResponse)
def show_name(
    request: Request,
    shown: bool = Form(...),
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Show the rider's first name to friends' friends, or stop."""
    store.set_name_shown(user.id, shown)
    return _render_sharing(request, store, store.get_user_by_id(user.id) or user)


@router.post("/sharing/{share_id}/accept", response_class=HTMLResponse)
def accept(
    request: Request,
    share_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Accept a friend's request to race."""
    store.accept_invite(user, share_id)
    return _render_sharing(request, store, user)


@router.post("/sharing/{share_id}/remove", response_class=HTMLResponse)
def remove(
    request: Request,
    share_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Decline, cancel or unlink a share."""
    store.remove_share(user, share_id)
    return _render_sharing(request, store, user)


@router.post("/cards/{card_id}/rename", response_class=HTMLResponse)
def rename_card(
    request: Request,
    card_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    card_name: str = Form(...),
):
    """Rename a clipper card. Returns updated card row partial."""
    card = store.get_clipper_card(card_id)

    if not card or card.user_id != user.id:
        return Response("Card not found", status_code=404)

    # A blank name keeps the old one; the row is re-rendered either way.
    card_name = card_name.strip()[:50]
    if card_name:
        store.update_card_name(card_id, card_name)
        card = card.model_copy(update={"card_name": card_name})
    return templates.TemplateResponse(
        request,
        "partials/card_row.html",
        {"card": card, **_bank_context([card], {})},
    )


@router.post("/cards/{card_id}/visibility", response_class=HTMLResponse)
def set_card_visibility(
    request: Request,
    card_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    hidden: bool = Form(...),
):
    """Hide a card from the dashboard or show it again; its rides are kept."""
    card = store.get_clipper_card(card_id)

    if not card or card.user_id != user.id:
        return Response("Card not found", status_code=404)

    store.set_card_hidden(card_id, hidden)
    card = card.model_copy(update={"hidden": hidden})
    return templates.TemplateResponse(
        request,
        "partials/card_row.html",
        {"card": card, **_bank_context([card], {})},
    )


@router.post("/clipper", response_class=HTMLResponse)
def connect_clipper(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    clipper_email: str = Form(...),
    clipper_password: str = Form(...),
    name: str = Form(""),
    limiter: LoginLimiter = Depends(get_login_limiter),
):
    """Connect (or reconnect) the user's Clipper account and find their cards.

    A new rider gives their first name in the same form; it's kept even if
    Clipper turns the sign-in away.
    """
    if name.strip() and not user.name:
        store.set_first_name(user, name)
    if not limiter.allow(user.id):
        return _error_banner(request, _TOO_MANY)
    try:
        # The first import finds the cards itself, so a new rider only waits
        # for Clipper to check the password.
        found = validate_and_discover(
            clipper_email, clipper_password, user.last_fetched_at is not None
        )
    except ClipperUnavailable:
        return _error_banner(
            request,
            "Clipper isn't responding right now, so we couldn't check your"
            " account. Please try again in a few minutes.",
        )
    if found is None:
        return _error_banner(request, "Clipper didn't accept that email and password.")

    account_numbers = [c.account_number for c in found]
    names = {c.account_number: c.nickname for c in found}
    another = _another_account(store, user, clipper_email, account_numbers)
    if account_numbers and user.last_fetched_at and not another:
        # Clipper had nothing for their first import, and now it does.
        another = not store.has_clipper_rides(user.id)
    store.set_clipper_credentials(user.id, clipper_email, clipper_password)
    if account_numbers:
        store.discover_and_sync_cards(user.id, account_numbers, names)
    if another:
        store.forget_last_fetch(user.id)
    if user.last_fetched_at is None or another:
        # Bring in their history now (back to 2023) rather than at 5 AM. The
        # import finds cards with older rides too, so a card unused lately
        # still turns up; the dashboard shows the import's progress.
        request_first_import(user.id)
        return Response(status_code=200, headers={"HX-Redirect": "/"})
    if local_date(user.last_fetched_at) < datetime.now(LOCAL_TZ).date():
        _catch_up(store, user)
        return Response(status_code=200, headers={"HX-Redirect": "/"})
    if account_numbers:
        return Response(status_code=200, headers={"HX-Redirect": "/"})

    # Saved, so the daily import picks the cards up once there are trips.
    return _clipper_account(
        request,
        store,
        user.id,
        headers={"HX-Retarget": "#clipper-account", "HX-Reswap": "outerHTML"},
    )


def _another_account(
    store: UserStore, user: User, clipper_email: str, account_numbers: list[str]
) -> bool:
    """Whether someone already imported is connecting a different Clipper login.

    After disconnecting, the old login is forgotten: cards they've never had
    are the sign then.
    """
    if user.last_fetched_at is None:
        return False
    if creds := store.decrypt_user_credentials(user):
        return creds["username"].strip().lower() != clipper_email.strip().lower()
    cards = store.get_user_clipper_cards(user.id, include_hidden=True)
    return bool(set(account_numbers) - {c.account_number for c in cards})


def _catch_up(store: UserStore, user: User) -> None:
    """Fetch the days a rider missed now, not at 5 AM; the dashboard follows it."""
    store.start_catch_up(user.id, datetime.now(UTC))
    if not request_first_import(user.id):
        store.record_fetch_failure(user.id, flag_reauth_at=None)


@router.post("/clipper/retry")
def retry_first_import(
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    limiter: LoginLimiter = Depends(get_login_limiter),
):
    """Start a fetch that Clipper failed again, without waiting a day.

    Not with a password Clipper has refused: that one needs changing first.
    """
    if catch_up_state(user) == "late" and limiter.allow(user.id):
        _catch_up(store, user)
        return RedirectResponse("/", status_code=303)
    stalled = import_state(user) == "stalled" and not user.needs_reauth
    if stalled and limiter.allow(user.id):
        # Marked first: the page then follows it, and a second press does nothing.
        store.clear_fetch_failures(user.id)
        if not request_first_import(user.id):
            store.record_fetch_failure(user.id, flag_reauth_at=None)
    return RedirectResponse("/", status_code=303)


def _clipper_account(
    request: Request,
    store: UserStore,
    user_id: str,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """The Clipper card row as it now stands."""
    user = store.get_user_by_id(user_id)
    creds = store.decrypt_user_credentials(user) if user else None
    return templates.TemplateResponse(
        request,
        "partials/clipper_account.html",
        {
            "user": user,
            "clipper_email": creds["username"] if creds else None,
            "cards": store.get_user_clipper_cards(user_id, include_hidden=True),
        },
        headers=headers,
    )


def _error_banner(request: Request, error: str) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "partials/connect_error.html",
        {"error": error},
    )


@router.post("/refresh-cards", response_class=HTMLResponse)
def refresh_cards(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    limiter: LoginLimiter = Depends(get_login_limiter),
):
    """Re-validate Clipper credentials and discover new cards.

    Problems come back as a banner above the card list with a 200: htmx
    doesn't swap error responses, so a 4xx would leave the button silent.
    """
    creds = store.decrypt_user_credentials(user)

    def card_list(error: str | None = None) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "partials/card_list.html",
            {
                "cards": [
                    c
                    for c in store.get_user_clipper_cards(user.id, include_hidden=True)
                    if c.kind == "clipper"
                ],
                "error": error,
            },
        )

    if not creds:
        return card_list("Connect Clipper first.")
    if not limiter.allow(user.id):
        return card_list(_TOO_MANY)

    try:
        found = validate_and_discover(creds["username"], creds["password"])
    except ClipperUnavailable:
        # Clipper's problem, not the password: don't flag a re-login.
        return card_list(
            "Clipper isn't responding right now. Please try again in a few minutes."
        )

    if found is None:
        # Same rule as the daily import: one refused login can be Clipper's
        # doing, so ask for a reconnect only after several in a row.
        store.record_fetch_failure(user.id, flag_reauth_at=REAUTH_AFTER_FAILURES)
        return card_list(
            "Clipper turned the sign-in away. If your Clipper password changed,"
            " update it below; otherwise try again later."
        )

    if found:
        store.discover_and_sync_cards(
            user.id,
            [c.account_number for c in found],
            {c.account_number: c.nickname for c in found},
        )
    return card_list()


@router.post("/clipper/disconnect", response_class=HTMLResponse)
def disconnect_clipper(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """Forget the Clipper login. Rides already imported stay on the dashboard."""
    store.disconnect_clipper(user.id)
    return _clipper_account(request, store, user.id)


DELETE_CONFIRMATION = "delete"


@router.post("/delete-account")
def delete_account(
    request: Request,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    confirm: str = Form(""),
):
    """Delete the account and its rides, then sign out."""
    if confirm.strip().lower() != DELETE_CONFIRMATION:
        return _error_banner(request, f'Type "{DELETE_CONFIRMATION}" to confirm.')
    store.delete_user(user)
    behind_access = EnvConfig.CF_ACCESS_TEAM_DOMAIN and EnvConfig.CF_ACCESS_AUD
    target = ACCESS_LOGOUT_PATH if behind_access else "/"
    return Response(status_code=200, headers={"HX-Redirect": target})


# --- Lyft Bike ---


def _tap_context(tap: TapAddress) -> dict:
    return {"tap": tap, "tap_email": tap.address(EnvConfig.TAP_DOMAIN)}


@router.get("/tap", response_class=HTMLResponse)
def tap_status(
    request: Request,
    user: User = Depends(require_auth),
    db: Database = Depends(get_db),
):
    """The forwarding address panel, polled until Gmail's code or a receipt."""
    return templates.TemplateResponse(
        request, "partials/tap_status.html", _tap_context(tap_address(db, user.id))
    )


@router.post("/tap/renew", response_class=HTMLResponse)
def tap_renew(
    request: Request,
    user: User = Depends(require_auth),
    db: Database = Depends(get_db),
):
    """Replace the forwarding address; the old one stops working."""
    return templates.TemplateResponse(
        request, "partials/tap_status.html", _tap_context(renew_token(db, user.id))
    )


@router.post("/lyft/membership", response_class=HTMLResponse)
def save_lyft_membership(
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    membership: str = Form(...),
    since: str = Form(""),
):
    """Whether the rider is a Lyft Bike member, which prices rides with no receipt.

    Answers with the line shown beside the button.
    """
    if membership == "always":
        value = None
    elif membership == NEVER_MEMBER:
        value = NEVER_MEMBER
    else:
        try:
            started = date.fromisoformat(since)
        except ValueError:
            return HTMLResponse("Enter the date your membership started.")
        if started > datetime.now(LOCAL_TZ).date():
            return HTMLResponse("That date hasn't happened yet.")
        value = started.isoformat()
    if value != user.bike_member_since:
        store.set_bike_member_since(user.id, value)
        request_rebuild()
        return HTMLResponse("Saved. Prices will update in a minute or two.")
    return HTMLResponse("Saved")


def _lyft_result(
    request: Request,
    store: UserStore,
    db: Database,
    user: User,
    *,
    error: str | None = None,
    message: str | None = None,
    updating: bool = False,
) -> HTMLResponse:
    cards = store.get_user_clipper_cards(user.id, include_hidden=True)
    return templates.TemplateResponse(
        request,
        "partials/lyft_upload_result.html",
        {
            "error": error,
            "message": message,
            "updating": updating,
            "cards": cards,
            "lyft_rides": store.lyft_rides(user.id),
            **_tap_context(tap_address(db, user.id)),
        },
    )


@router.post("/lyft/upload", response_class=HTMLResponse)
def upload_lyft_download(
    request: Request,
    file: Annotated[UploadFile, File()],
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    db: Database = Depends(get_db),
):
    """Store the bike rides in the rider's lyft_bike_scooters.csv.

    Only that one file of Lyft's data download is accepted. The rest of the
    download (car rides, payments, places) stays on the rider's computer: a
    whole zip is refused without being opened.
    """
    raw = file.file.read(MAX_CSV_BYTES + 1)
    if zipfile.is_zipfile(io.BytesIO(raw)):
        return _lyft_result(
            request,
            store,
            db,
            user,
            error=f"Open the zip and upload only {DOWNLOAD_FILE}.",
        )
    if len(raw) > MAX_CSV_BYTES:
        return _lyft_result(
            request,
            store,
            db,
            user,
            error="That file is too big to be Lyft's bike CSV.",
        )
    try:
        rides = parse_download_csv(raw.decode("utf-8-sig"))
    except (DownloadError, UnicodeDecodeError):
        return _lyft_result(
            request,
            store,
            db,
            user,
            error=f"That isn't Lyft's {DOWNLOAD_FILE}.",
        )
    unlocked = [r for r in rides if r["unlocked_at"]]
    if not unlocked:
        return _lyft_result(
            request, store, db, user, error="That download has no bike rides in it."
        )
    new = min(store_download(db, user.id, rides), len(unlocked))
    if new:
        request_rebuild()
    return _lyft_result(
        request,
        store,
        db,
        user,
        message=_lyft_message(len(unlocked), new),
        updating=bool(new),
    )


def _lyft_message(seen: int, new: int) -> str:
    if not new:
        return f"Nothing new. {_already_here(seen)}"
    added = f"Added {_plural(new, 'bike ride')}."
    return f"{added} {_already_here(seen - new, rest=True)}".strip()


# --- Contactless bank cards ---


def _bank_context(
    cards: list[ClipperCard], rides: dict[str, tuple[str, str, int]]
) -> dict:
    bank_cards = [c for c in cards if c.kind == "bank"]
    now = datetime.now(UTC).replace(tzinfo=None)
    return {
        "bank_cards": bank_cards,
        "bank_rides": rides,
        "bank_due": {c.id for c in due_for_upload(bank_cards, now)},
        "last_month": last_month(now),
    }


def _upload_result(
    request: Request,
    store: UserStore,
    user: User,
    *,
    error: str | None = None,
    message: str | None = None,
    updating: bool = False,
) -> HTMLResponse:
    cards = store.get_user_clipper_cards(user.id, include_hidden=True)
    return templates.TemplateResponse(
        request,
        "partials/bank_upload_result.html",
        {
            "error": error,
            "message": message,
            "updating": updating,
            **_bank_context(cards, store.bank_card_rides(user.id)),
        },
    )


@router.post("/bank-cards/upload", response_class=HTMLResponse)
def upload_bank_history(
    request: Request,
    file: Annotated[UploadFile, File()],
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
    db: Database = Depends(get_db),
    card_id: Annotated[str, Form()] = "new",
    new_card_name: Annotated[str, Form()] = "",
):
    """Store a bank card trip history CSV the rider downloaded from Clipper."""
    raw = file.file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        return _upload_result(
            request, store, user, error="That file is too big to be a trip history."
        )
    try:
        rides = parse_bankcard_csv(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return _upload_result(
            request,
            store,
            user,
            error="That isn't a CSV file. Upload the file Clipper downloads.",
        )
    except NotBankCardCsv as e:
        return _upload_result(request, store, user, error=str(e))

    if card_id == "new":
        name = new_card_name.strip()[:50] or "Bank card"
        card = store.create_bank_card(user.id, name)
    else:
        card = store.get_clipper_card(card_id)
        if not card or card.user_id != user.id or card.kind != "bank":
            return Response("Card not found", status_code=404)

    stored = store_bank_rides(db, user.id, card.account_number, rides)
    changed = bool(stored.new or stored.updated or stored.moved)
    if changed:
        request_rebuild()

    return _upload_result(
        request,
        store,
        user,
        message=_upload_message(card.card_name, stored),
        updating=changed,
    )


@router.post("/bank-cards/{card_id}/no-rides", response_class=HTMLResponse)
def no_bank_rides(
    request: Request,
    card_id: str,
    user: User = Depends(require_auth),
    store: UserStore = Depends(get_user_store),
):
    """The dashboard banner's "I didn't ride", from the card's row in Settings."""
    now = datetime.now(UTC).replace(tzinfo=None)
    cards = store.get_user_clipper_cards(user.id, include_hidden=True)
    if card_id not in {c.id for c in cards if c.kind == "bank"}:
        return Response("Card not found", status_code=404)
    if card_id in {c.id for c in due_for_upload(cards, now)}:
        store.mark_uploaded(card_id, month_start(now))
        cards = store.get_user_clipper_cards(user.id, include_hidden=True)
    return templates.TemplateResponse(
        request,
        "partials/bank_no_rides.html",
        {
            "card": next(c for c in cards if c.id == card_id),
            **_bank_context(cards, store.bank_card_rides(user.id)),
        },
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _already_here(n: int, *, rest: bool = False) -> str:
    """How many of a file's rides were stored before (``rest``: after others)."""
    if not n:
        return ""
    if rest:
        return f"The other {'one was' if n == 1 else f'{n} were'} already here."
    return f"{'That ride was' if n == 1 else f'All {n} rides were'} already here."


def _upload_message(card_name: str, stored: BankStoreResult) -> str:
    """What an upload did, in a sentence or two."""
    if not stored.seen:
        return f"That file has no rides. Saved as {card_name}'s latest upload."
    parts = []
    if stored.new:
        parts.append(f"Added {_plural(stored.new, 'ride')} to {card_name}.")
    if stored.moved:
        parts.append(
            f"Moved {_plural(stored.moved, 'ride')} to {card_name}"
            " from another of your bank cards."
        )
    if stored.updated:
        parts.append(f"Corrected {_plural(stored.updated, 'ride')}.")
    if stored.on_clipper_card:
        parts.append(
            f"Left out {_plural(stored.on_clipper_card, 'ride')}"
            " already on your Clipper card."
        )
    already = stored.seen - stored.new - stored.updated - stored.moved
    already -= stored.on_clipper_card
    if not parts:
        parts.append("Nothing new.")
        parts.append(_already_here(already))
    elif already:
        parts.append(_already_here(already, rest=True))
    return " ".join(parts)
