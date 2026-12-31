"""Data models for ClipperTV."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

# users.bike_member_since for someone who has never been a Lyft Bike member.
NEVER_MEMBER = "never"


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
    handle: str | None = Field(None, description="Name in their /race/ link")
    race_code: str | None = Field(
        None, description="The link's unguessable half; opening it starts a race"
    )
    name_shown: bool | None = Field(
        None,
        description="Friends' friends can see their first name and pick them to"
        " race; None if never asked, which counts as no",
    )
    catch_up_at: datetime | None = Field(
        None,
        description="When a fetch of missed days was started (naive UTC); None"
        " once they're in",
    )
    news_from: datetime | None = Field(
        None, description="When their first import finished; later rides can be news"
    )
    news_seen: list[str] = Field(
        default_factory=list, description="Keys of the news they've dismissed"
    )
    import_done_at: datetime | None = Field(
        None, description="When their first import finished (naive UTC)"
    )
    import_seen_at: datetime | None = Field(
        None, description="When they first opened the dashboard after that"
    )
    bike_member_since: str | None = Field(
        None,
        description="Lyft Bike membership, for pricing rides with no receipt: the"
        " day it started (YYYY-MM-DD) or 'never'; None means every ride was a"
        " member's",
    )
    clipper_card_count: int | None = Field(
        None, description="Cards their Clipper account lists; None if never read"
    )
    orders_fetched_at: datetime | None = Field(
        None, description="Last read of their Clipper order history (naive UTC)"
    )
    linked_at: datetime | None = Field(
        None, description="On a viewer's friend: when the two linked (not stored)"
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

    @property
    def race_label(self) -> str:
        """Label on their public race page: first name, else the handle.

        Anyone can open that page, so nothing from their email shows there,
        nor a last name they gave for friends.
        """
        if self.name and self.name.strip():
            return self.name.split()[0]
        handle = self.handle or "A friend"
        return handle.capitalize() if handle.isalpha() else handle

    def seen_by_asker(self, via_handle: str) -> User:
        """This user as shown to someone who never learned their email.

        They asked through this user's race link, joined by one, or picked
        each other from the people they may know.

        A missing display name falls back to the link's name (the old one if
        the link is now off).
        """
        known = self.model_copy(update={"handle": self.handle or via_handle})
        return known.model_copy(update={"name": known.race_label})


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
    via_handle: str | None = Field(
        None, description="Invitee's race link the inviter asked through, if any"
    )
    accepted_at: datetime | None = Field(None, description="When it was accepted")
    told: bool = Field(False, description="The inviter has seen that this was accepted")
    kind: Literal["ask", "link", "pick"] = Field(
        "ask",
        description="'ask' shows the inviter's email to the invitee; 'link' (joined"
        " by a race link's code) and 'pick' (from people they may know) don't",
    )
    owner_told: bool = Field(
        True, description="The link's owner has seen that this person joined"
    )


class ShareView(BaseModel):
    """A share as one user sees it, with the other person resolved."""

    share: ComparisonShare
    other_label: str = Field(..., description="Other person's display label")
    other_id: str | None = Field(
        None, description="Other person's user id, once linked"
    )
    other_email: str | None = Field(
        ..., description="Other person's email; None if this user never learned it"
    )


class Acquaintance(BaseModel):
    """Someone a rider may know: a friend's friend who shows their first name."""

    id: str = Field(..., description="Their user id")
    name: str = Field(..., description="First name")
    friend: str | None = Field(None, description="A friend they share")
    state: Literal["open", "picked", "picked_you", "racing"] = "open"
    share_id: str | None = Field(None, description="The pick, to take it back")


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
    card_type: str | None = Field(
        None, description="Clipper's name for its fares ('Adult', 'Senior'), if read"
    )
    created_at: datetime = Field(
        default_factory=datetime.now, description="Card registration timestamp"
    )

    model_config = ConfigDict(from_attributes=True)
