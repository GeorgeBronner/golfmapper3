import builtins
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _now():
    return datetime.now(timezone.utc)


def course_display_name(club_name: str | None, course_name: str | None) -> str:
    """Shared by Courses.display_name and column-only queries (map points)
    that never load a full Courses object."""
    if club_name and course_name and club_name != course_name:
        return f"{club_name} - {course_name}"
    return course_name or club_name or ""


class Courses(Base):
    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    club_name: Mapped[str | None] = mapped_column(String)
    course_name: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    city: Mapped[str | None] = mapped_column(String)
    state: Mapped[str | None] = mapped_column(String)
    country: Mapped[str | None] = mapped_column(String)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    user_courses: Mapped[list["UserCourses"]] = relationship(
        "UserCourses", back_populates="course", cascade="all, delete-orphan"
    )

    @property
    def display_name(self):
        return course_display_name(self.club_name, self.course_name)

    def __repr__(self):
        return f"<course: {self.display_name}, {self.state}>"


class Users(Base):
    def __repr__(self):
        return f"User({self.username}, {self.email}, {self.first_name}, {self.last_name}, {self.role})"

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True, autoincrement=True)
    # The DB allows NULL in the columns typed non-Optional below, but the app always sets them.
    email: Mapped[str] = mapped_column(String, unique=True, nullable=True)
    username: Mapped[str] = mapped_column(String, unique=True, nullable=True)
    first_name: Mapped[str] = mapped_column(String, nullable=True)
    last_name: Mapped[str] = mapped_column(String, nullable=True)
    hashed_password: Mapped[str] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=True)
    role: Mapped[str] = mapped_column(String, nullable=True)
    # Bumped whenever the password changes, so tokens issued before the
    # change stop working instead of remaining valid until they expire.
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now, onupdate=_now)

    courses: Mapped[list["UserCourses"]] = relationship(
        "UserCourses", back_populates="user", cascade="all, delete-orphan"
    )


class UserCourses(Base):
    def __repr__(self):
        return f"Course ({self.course_id}, {self.user_id}, {self.year})"

    __tablename__ = "user_courses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    course_id: Mapped[int] = mapped_column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now, onupdate=_now)

    user: Mapped["Users"] = relationship("Users", back_populates="courses")
    course: Mapped["Courses"] = relationship("Courses", back_populates="user_courses")

    __table_args__ = (
        # One entry per course per user (applies to freshly created databases;
        # existing DBs keep the old constraint — the application-level check in
        # add_user_course enforces the rule either way).
        UniqueConstraint("user_id", "course_id", name="uq_user_course"),
    )


class CourseRequests(Base):
    __tablename__ = "course_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    request_type: Mapped[str] = mapped_column(String, nullable=False)  # "new_course" | "location_change"
    status: Mapped[str] = mapped_column(
        String, default="pending", nullable=False
    )  # "pending" | "approved" | "rejected"

    submitted_by_user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)

    # Only for location_change
    course_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("courses.id"), nullable=True)
    original_latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    original_longitude: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Proposed values (all fields for new_course; lat/lng for location_change)
    club_name: Mapped[str | None] = mapped_column(String, nullable=True)
    course_name: Mapped[str | None] = mapped_column(String, nullable=True)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    city: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str | None] = mapped_column(String, nullable=True)
    country: Mapped[str | None] = mapped_column(String, nullable=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)

    # Admin review
    reviewed_by_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    review_message: Mapped[str | None] = mapped_column(String, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_course_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("courses.id"), nullable=True)

    created_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, default=_now, onupdate=_now)

    submitted_by: Mapped["Users"] = relationship("Users", foreign_keys=[submitted_by_user_id])
    reviewed_by: Mapped["Users | None"] = relationship("Users", foreign_keys=[reviewed_by_user_id])
    course: Mapped["Courses | None"] = relationship("Courses", foreign_keys=[course_id])

    __table_args__ = (
        # One pending location-change request per (user, course) — status is
        # mutable (pending -> approved/rejected), so this has to be a partial
        # index rather than a plain UniqueConstraint. Applies to freshly
        # created databases only, same as uq_user_course above; the
        # application-level check in submit_location_change enforces the
        # rule for the existing production DB either way.
        Index(
            "uq_pending_location_change",
            "submitted_by_user_id",
            "request_type",
            "course_id",
            unique=True,
            sqlite_where=status == "pending",
            postgresql_where=status == "pending",
        ),
    )


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=_now)

    __table_args__ = (Index("ix_prt_token_hash", "token_hash"),)


class RankingLists(Base):
    __tablename__ = "ranking_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Stable key, e.g. "golf-digest-us-public"; the seed script matches on it.
    slug: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    publisher: Mapped[str] = mapped_column(String, nullable=False)
    scope: Mapped[str] = mapped_column(String, nullable=False)  # e.g. "us-public"
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)

    editions: Mapped[list["RankingEditions"]] = relationship(
        "RankingEditions", back_populates="list", cascade="all, delete-orphan"
    )


class RankingEditions(Base):
    __tablename__ = "ranking_editions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    list_id: Mapped[int] = mapped_column(Integer, ForeignKey("ranking_lists.id"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String, nullable=False)  # "2021-22"
    start_year: Mapped[int] = mapped_column(Integer, nullable=False)  # sort key: first year of the edition
    published_on: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # "2021-09" or "2013-01-07"; precision varies
    source_url: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)

    list: Mapped["RankingLists"] = relationship("RankingLists", back_populates="editions")
    entries: Mapped[builtins.list["RankingEntries"]] = relationship(
        "RankingEntries", back_populates="edition", cascade="all, delete-orphan"
    )

    __table_args__ = (UniqueConstraint("list_id", "label", name="uq_ranking_edition_label"),)


class RankingEntries(Base):
    __tablename__ = "ranking_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    edition_id: Mapped[int] = mapped_column(Integer, ForeignKey("ranking_editions.id"), nullable=False, index=True)
    course_id: Mapped[int] = mapped_column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    # Unique per edition. Tied entries get consecutive ranks in list order, and
    # rank_label keeps what was printed ("T53") so the tie is not lost.
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    rank_label: Mapped[str | None] = mapped_column(String, nullable=True)  # only set for ties
    access: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # "public" | "private" as printed; blank when not stated
    prior_rank: Mapped[str | None] = mapped_column(String, nullable=True)  # as printed: "12", "T48", "NEW", "NR"
    # Names change between editions (Longaberger is now The Virtues).
    published_name: Mapped[str] = mapped_column(String, nullable=False)
    points: Mapped[float | None] = mapped_column(Float, nullable=True)

    edition: Mapped["RankingEditions"] = relationship("RankingEditions", back_populates="entries")
    course: Mapped["Courses"] = relationship("Courses")

    __table_args__ = (
        UniqueConstraint("edition_id", "course_id", name="uq_ranking_entry_course"),
        UniqueConstraint("edition_id", "rank", name="uq_ranking_entry_rank"),
    )
