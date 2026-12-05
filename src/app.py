import json, os
from calendar import monthrange
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from uuid import UUID
from sqlalchemy.exc import IntegrityError
from db import db, User, StudySession, SessionDetails, Task
from progress import DAY, bear_status, calendar_days, current_streak, totals_by_day
from flask import Flask, request, jsonify
from werkzeug.exceptions import HTTPException

db_filename = "database.db"
app = Flask(__name__)


app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_filename}"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ECHO"] = True
db.init_app(app)
with app.app_context():
    db.create_all()


def success_response(data, code=200):
    return json.dumps(data), code


def failure_response(message, code=404):
    return json.dumps({"error": message}), code


@app.errorhandler(HTTPException)
def http_error(error):
    return failure_response(error.description, error.code)


def valid_daily_goal(minutes):
    return type(minutes) is int and 1 <= minutes <= 2**31 - 1


@app.route("/api/users/", methods=["POST"])
def create_user():
    """Create a user"""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return failure_response("A JSON object is required", 400)

    name = body.get("name")
    user_timezone = body.get("timezone", "America/New_York")
    daily_goal_minutes = body.get("daily_goal_minutes", 120)

    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200:
        return failure_response("name must contain 1 to 200 characters", 400)

    if not valid_daily_goal(daily_goal_minutes):
        return failure_response(
            "daily_goal_minutes must be a positive 32-bit integer", 400
        )

    if not isinstance(user_timezone, str):
        return failure_response("A valid timezone is required", 400)

    try:
        ZoneInfo(user_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return failure_response("A valid timezone is required", 400)

    user = User(
        name=name.strip(),
        timezone=user_timezone,
        daily_goal_minutes=daily_goal_minutes,
    )

    db.session.add(user)
    db.session.commit()
    return success_response(user.serialize(), 201)


@app.route("/api/users/<int:user_id>/", methods=["GET"])
def get_user(user_id):
    """Get a user by their user id"""
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return failure_response("User not found")

    sessions = (
        StudySession.query.filter_by(user_id=user_id)
        .order_by(StudySession.ended_at, StudySession.id)
        .all()
    )

    response = user.serialize()
    response["sessions"] = [session.serialize() for session in sessions]
    return success_response(response)


@app.route("/api/users/<int:user_id>/goal/", methods=["POST"])
def update_goal(user_id):
    """Update the user's daily study goal in minutes."""
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return failure_response("User not found")

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return failure_response("A JSON object is required", 400)

    minutes = body.get("daily_goal_minutes")
    if not valid_daily_goal(minutes):
        return failure_response(
            "daily_goal_minutes must be a positive 32-bit integer", 400
        )

    user.daily_goal_minutes = minutes
    db.session.commit()
    return success_response(user.serialize())


@app.route("/api/users/<int:user_id>/sessions/", methods=["POST"])
def create_study_session(user_id):
    """Create a study session for user based on user id"""
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return failure_response("User not found")

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return failure_response("A JSON object is required", 400)

    duration_seconds = body.get("duration_seconds")
    ended_at = body.get("ended_at")

    if type(duration_seconds) is not int or duration_seconds <= 0:
        return failure_response("duration_seconds must be a positive integer", 400)

    if not isinstance(ended_at, str):
        return failure_response(
            "ended_at must be an ISO 8601 timestamp with a timezone", 400
        )

    try:
        timestamp = ended_at[:-1] + "+00:00" if ended_at.endswith("Z") else ended_at
        parsed_end = datetime.fromisoformat(timestamp)

        if parsed_end.tzinfo is None or parsed_end.utcoffset() is None:
            raise ValueError("Missing timezone")

        utc_end = parsed_end.astimezone(timezone.utc)
        study_date = utc_end.astimezone(ZoneInfo(user.timezone)).date()

    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        return failure_response(
            "ended_at must be an ISO 8601 timestamp with a valid timezone",
            400,
        )

    mode = body.get("mode", "timer")
    if mode not in ("timer", "stopwatch"):
        return failure_response("mode must be timer or stopwatch", 400)

    client_id = body.get("client_id")
    if client_id is not None:
        if not isinstance(client_id, str):
            return failure_response("client_id must be a UUID string", 400)
        try:
            client_id = str(UUID(client_id))
        except ValueError:
            return failure_response("client_id must be a UUID string", 400)

    session = StudySession(
        user_id=user.id,
        ended_at=utc_end.replace(tzinfo=None),
        duration_seconds=duration_seconds,
        study_date=study_date,
    )

    session.details = SessionDetails(user_id=user_id, mode=mode, client_id=client_id)
    db.session.add(session)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if client_id is None:
            raise

        # A retry can arrive while the original request is still finishing.
        details = SessionDetails.query.filter_by(
            user_id=user_id, client_id=client_id
        ).first()
        if details is None:
            raise

        saved = db.session.get(StudySession, details.session_id)
        if (
            saved.duration_seconds != duration_seconds
            or saved.ended_at != utc_end.replace(tzinfo=None)
            or details.mode != mode
        ):
            return failure_response(
                "client_id already used for different session data", 409
            )
        return success_response(saved.serialize())

    return success_response(session.serialize(), 201)


@app.route("/api/sessions/<int:session_id>/", methods=["DELETE"])
def delete_study_session(session_id):
    """Delete study session by session id"""
    session = StudySession.query.filter_by(id=session_id).first()
    if session is None:
        return failure_response("Study session not found")

    response = session.serialize()
    db.session.delete(session)
    db.session.commit()
    return success_response(response)


def task_fields(body, creating=False):
    """Validate editable fields and normalize a deadline to UTC for SQLite."""
    if not isinstance(body, dict) or not body:
        raise ValueError("A JSON object with at least one task field is required")
    if body.keys() - {"title", "due_at", "completed"}:
        raise ValueError("Valid task fields are title, due_at, and completed")

    fields = body.copy()
    if creating or "title" in fields:
        title = fields.get("title")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
            raise ValueError("title must contain 1 to 200 characters")
        fields["title"] = title.strip()

    if "completed" in fields and type(fields["completed"]) is not bool:
        raise ValueError("completed must be true or false")

    if fields.get("due_at") is not None:
        value = fields["due_at"]
        message = "due_at must be an ISO 8601 timestamp with a timezone or null"
        if not isinstance(value, str):
            raise ValueError(message)
        try:
            timestamp = value[:-1] + "+00:00" if value.endswith("Z") else value
            deadline = datetime.fromisoformat(timestamp)
            if deadline.tzinfo is None:
                raise ValueError(message)
            fields["due_at"] = deadline.astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError, OverflowError):
            raise ValueError(message) from None
    return fields


@app.route("/api/users/<int:user_id>/tasks/", methods=["POST"])
def create_task(user_id):
    """Create a task for the given user."""
    if User.query.filter_by(id=user_id).first() is None:
        return failure_response("User not found")

    try:
        fields = task_fields(request.get_json(silent=True), creating=True)
    except ValueError as error:
        return failure_response(str(error), 400)

    task = Task(user_id=user_id, **fields)
    db.session.add(task)
    db.session.commit()
    return success_response(task.serialize(), 201)


@app.route("/api/users/<int:user_id>/tasks/", methods=["GET"])
def get_tasks(user_id):
    """List open tasks first, then sort by deadline with undated tasks last."""
    if User.query.filter_by(id=user_id).first() is None:
        return failure_response("User not found")

    tasks = (
        Task.query.filter_by(user_id=user_id)
        .order_by(Task.completed, Task.due_at.is_(None), Task.due_at, Task.id)
        .all()
    )
    return success_response({"tasks": [task.serialize() for task in tasks]})


@app.route("/api/users/<int:user_id>/tasks/<int:task_id>/", methods=["POST"])
def update_task(user_id, task_id):
    """Change only the task fields supplied in the request."""
    task = Task.query.filter_by(id=task_id, user_id=user_id).first()
    if task is None:
        return failure_response("Task not found")

    try:
        fields = task_fields(request.get_json(silent=True))
    except ValueError as error:
        return failure_response(str(error), 400)

    for field, value in fields.items():
        setattr(task, field, value)
    db.session.commit()
    return success_response(task.serialize())


@app.route("/api/users/<int:user_id>/tasks/<int:task_id>/", methods=["DELETE"])
def delete_task(user_id, task_id):
    """Delete one of the user's tasks."""
    task = Task.query.filter_by(id=task_id, user_id=user_id).first()
    if task is None:
        return failure_response("Task not found")

    response = task.serialize()
    db.session.delete(task)
    db.session.commit()
    return success_response(response)


@app.route("/api/users/<int:user_id>/calendar/", methods=["GET"])
def get_calendar(user_id):
    """Return study totals for every local day of the requested month."""
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return failure_response("User not found")

    today = datetime.now(ZoneInfo(user.timezone)).date()
    month = request.args.get("month", today.isoformat()[:7])
    try:
        start = date.fromisoformat(month + "-01")
        if start.isoformat()[:7] != month:
            raise ValueError
    except ValueError:
        return failure_response("month must be YYYY-MM", 400)

    end = start.replace(day=monthrange(start.year, start.month)[1])
    totals = totals_by_day(user_id, start, end)
    days = calendar_days(start, end, totals, user.daily_goal_minutes * 60)
    return success_response({"month": month, "days": days})


@app.route("/api/users/<int:user_id>/dashboard/", methods=["GET"])
def get_dashboard(user_id):
    """Return daily progress, streak, bear level, weekly activity and next task."""
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return failure_response("User not found")

    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(user.timezone)).date()
    totals = totals_by_day(user_id, end=today)
    streak = current_streak(today, totals)
    monday = today - today.weekday() * DAY
    week = calendar_days(monday, monday + 6 * DAY, totals, user.daily_goal_minutes * 60)
    upcoming_task = (
        Task.query.filter(
            Task.user_id == user_id,
            Task.completed.is_(False),
            Task.due_at >= now.replace(tzinfo=None),
        )
        .order_by(Task.due_at, Task.id)
        .first()
    )
    return success_response(
        {
            "date": today.isoformat(),
            "studied_seconds": totals.get(today, 0),
            "daily_goal_minutes": user.daily_goal_minutes,
            "streak_days": streak,
            "bear": bear_status(streak),
            "week": week,
            "upcoming_task": upcoming_task.serialize() if upcoming_task else None,
        }
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
