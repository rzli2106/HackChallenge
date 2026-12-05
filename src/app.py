import json, os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from uuid import UUID
from sqlalchemy.exc import IntegrityError
from db import db, User, StudySession, SessionDetails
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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
