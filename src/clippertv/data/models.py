"""Data models for ClipperTV."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class User(BaseModel):
    """User account, identified by their Cloudflare Access sign-in email."""

    id: str = Field(..., description="Unique user identifier")
    email: EmailStr = Field(..., description="Sign-in email (from Cloudflare Access)")
    name: str | None = Field(None, description="User's display name")
    credentials_encrypted: str | None = Field(
        None, description="Fernet-encrypted Clipper password for scraping"
    )
    needs_reauth: bool = Field(
        default=False, description="Set when scheduler detects stale credentials"
    )
    display_categories: list[str] | None = Field(
        None, description="Ordered list of transit categories to show on dashboard"
    )
    created_at: datetime = Field(
        default_factory=datetime.now, description="Account creation timestamp"
    )
    updated_at: datetime = Field(
        default_factory=datetime.now, description="Last update timestamp"
    )
    last_fetched_at: datetime | None = Field(
        None, description="Last successful fetch from Clipper (naive UTC)"
    )
    fetch_failures: int = Field(
        default=0, description="Clipper fetches that have failed in a row"
    )

    model_config = ConfigDict(from_attributes=True)

    @property
    def public_label(self) -> str:
        """Label shown to other people: display name, else email local part.

        Never the full email, so a linked friend's chart doesn't expose it.
        """
        if self.name and self.name.strip():
            return self.name.strip()
        local = self.email.split("@", 1)[0]
        return local.capitalize() if local.isalpha() else local


class ComparisonShare(BaseModel):
    """A mutual comparison link between two users, pending or accepted."""

    id: str = Field(..., description="Unique share identifier")
    inviter_user_id: str = Field(..., description="User who sent the invite")
    invitee_email: str = Field(..., description="Invited email, lowercased")
    invitee_user_id: str | None = Field(
        None, description="Invitee's user ID, set on acceptance"
    )
    status: str = Field(..., description="'pending' or 'accepted'")
    created_at: datetime = Field(
        default_factory=datetime.now, description="Invite timestamp"
    )


class InviteLink(BaseModel):
    """An unused friend invite link, as its sender sees it."""

    id: str = Field(..., description="Unique link identifier")
    token: str = Field(..., description="Secret part of the link's address")
    expires_at: datetime = Field(..., description="When it stops working (naive UTC)")


class OpenedInvite(BaseModel):
    """What someone opening an invite link should see.

    ``open``: they can accept. ``own``: they sent it. ``linked``: the two are
    already linked. ``gone``: expired, used by someone else, or never existed.
    """

    state: Literal["open", "own", "linked", "gone"]
    inviter_label: str | None = Field(None, description="Sender's display label")


class ShareView(BaseModel):
    """A share as one user sees it, with the other person resolved."""

    share: ComparisonShare
    other_label: str = Field(..., description="Other person's display label")
    other_email: str = Field(..., description="Other person's email")


class ClipperCard(BaseModel):
    """Clipper card associated with user."""

    id: str = Field(..., description="Unique card identifier")
    user_id: str = Field(..., description="ID of the user who owns this card")
    account_number: str = Field(
        ...,
        description="Clipper account number (long form, e.g. '100000000002');"
        " for a bank card, a made-up 'bank-...' id",
    )
    card_name: str = Field(
        ..., description="The card's label (e.g. 'Card 1', 'Work'), not a person"
    )
    hidden: bool = Field(False, description="Hidden from the dashboard")
    kind: str = Field(
        "clipper",
        description="'clipper', 'bank' for a contactless bank card, or 'lyft'"
        " for the rider's Lyft Bike rides",
    )
    uploaded_at: datetime | None = Field(
        None, description="A bank card's last uploaded trip history (UTC)"
    )
    created_at: datetime = Field(
        default_factory=datetime.now, description="Card registration timestamp"
    )

    model_config = ConfigDict(from_attributes=True)
