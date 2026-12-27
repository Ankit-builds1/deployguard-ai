"""Calculate local demo readiness times."""

from datetime import datetime, timedelta


def plan(now: datetime, target: str, preparation: int, duration: int) -> list[datetime]:
    if not 0 <= preparation <= 60 or not 0 <= duration <= 60:
        raise ValueError("Preparation and duration must each be between 0 and 60 minutes")
    event = datetime.fromisoformat(target) if target else now
    if event.tzinfo is None:
        raise ValueError("Include the timezone offset in demo_target")
    if event < now - timedelta(minutes=15) or event > now + timedelta(minutes=60):
        raise ValueError(
            "Dispatch up to one hour before the demo or within 15 minutes of its start"
        )
    start = max(now, event - timedelta(minutes=preparation))
    times = [start]
    if duration:
        end = event + timedelta(minutes=duration)
        if end - start < timedelta(minutes=15):
            raise ValueError("Allow at least 15 minutes between demo checks")
        times.append(end)
    return times
