from datetime import timedelta

from sqlalchemy import func

from db import StudySession, db

LEVELS = [(0, "sleeping"), (1, "awake"), (3, "coffee"), (7, "study_mode")]
DAY = timedelta(days=1)


def totals_by_day(user_id, start=None, end=None):
    query = db.session.query(
        StudySession.study_date, func.sum(StudySession.duration_seconds)
    )
    query = query.filter(StudySession.user_id == user_id)
    if start is not None:
        query = query.filter(StudySession.study_date >= start)
    if end is not None:
        query = query.filter(StudySession.study_date <= end)
    return dict(query.group_by(StudySession.study_date).all())


def calendar_days(start, end, totals, goal_seconds):
    days = []
    for offset in range((end - start).days + 1):
        day = start + offset * DAY
        seconds = totals.get(day, 0)
        days.append(
            {
                "date": day.isoformat(),
                "studied_seconds": seconds,
                "studied": seconds > 0,
                "goal_met": seconds >= goal_seconds,
            }
        )
    return days


def current_streak(today, totals):
    day = today if today in totals else today - DAY
    count = 0
    while day in totals:
        count += 1
        day -= DAY
    return count


def bear_status(streak):
    level = max(i for i, (threshold, _) in enumerate(LEVELS) if threshold <= streak)
    threshold, state = LEVELS[level]
    next_level = LEVELS[level + 1] if level + 1 < len(LEVELS) else None
    return {
        "state": state,
        "level_start_days": threshold,
        "next_state": next_level[1] if next_level else None,
        "next_level_days": next_level[0] if next_level else None,
    }
