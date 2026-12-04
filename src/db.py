from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class User(db.Model):
    """
    Has id, name, timezone, daily_goal_minutes
    """

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String, nullable=False)
    timezone = db.Column(db.String, nullable=False, default="America/New_York")
    daily_goal_minutes = db.Column(db.Integer, nullable=False, default=120)

    tasks = db.relationship("Task", back_populates="user", cascade="all, delete-orphan")
    sessions = db.relationship(
        "StudySession", back_populates="user", cascade="all, delete-orphan"
    )

    def __init__(self, **kwargs):
        self.timezone = kwargs.get("timezone", "America/New_York")
        self.name = kwargs.get("name")
        self.daily_goal_minutes = kwargs.get("daily_goal_minutes", 120)

    def simple_serialize(self):
        """Return a user without its relationships."""
        return {
            "id": self.id,
            "timezone": self.timezone,
            "name": self.name,
            "daily_goal_minutes": self.daily_goal_minutes,
        }

    def serialize(self):
        return {
            "id": self.id,
            "name": self.name,
            "timezone": self.timezone,
            "daily_goal_minutes": self.daily_goal_minutes,
        }


class StudySession(db.Model):
    """
    Has id, user_id, ended_at, duration_seconds, study_date
    """

    __tablename__ = "study_sessions"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # Store UTC timestamps without timezone information in SQLite.
    ended_at = db.Column(db.DateTime, nullable=False)
    duration_seconds = db.Column(db.Integer, nullable=False)

    # Time zone adjusted
    study_date = db.Column(db.Date, nullable=False)

    user = db.relationship("User", back_populates="sessions")

    details = db.relationship(
        "SessionDetails", uselist=False, cascade="all, delete-orphan", lazy="joined"
    )

    def __init__(self, **kwargs):
        self.user_id = kwargs.get("user_id")
        self.ended_at = kwargs.get("ended_at")
        self.duration_seconds = kwargs.get("duration_seconds")
        self.study_date = kwargs.get("study_date")

    def simple_serialize(self):
        """Return a study session without its relationships."""
        return {
            "id": self.id,
            "ended_at": self.ended_at.isoformat() + "Z",
            "duration_seconds": self.duration_seconds,
            "study_date": self.study_date.isoformat(),
        }

    def serialize(self):
        return {
            "id": self.id,
            "user_id": self.user_id,
            "mode": self.details.mode if self.details else "timer",
            "ended_at": self.ended_at.isoformat() + "Z",
            "duration_seconds": self.duration_seconds,
            "study_date": self.study_date.isoformat(),
        }


class SessionDetails(db.Model):
    """Optional metadata kept separately so existing session rows still work."""

    __tablename__ = "session_details"
    session_id = db.Column(
        db.Integer, db.ForeignKey("study_sessions.id"), primary_key=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    client_id = db.Column(db.String(36))
    mode = db.Column(db.String, nullable=False)
    __table_args__ = (db.UniqueConstraint("user_id", "client_id"),)


class Task(db.Model):
    __tablename__ = "tasks"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=False, index=True
    )
    title = db.Column(db.String(200), nullable=False)
    due_at = db.Column(db.DateTime)
    completed = db.Column(db.Boolean, nullable=False, default=False)
    user = db.relationship("User", back_populates="tasks")

    def serialize(self):
        return {
            "id": self.id,
            "user_id": self.user_id,
            "title": self.title,
            "due_at": self.due_at.isoformat() + "Z" if self.due_at else None,
            "completed": self.completed,
        }
