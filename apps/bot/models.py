import datetime
import html


def _text(value: object) -> str:
    """Treat non-string fields from older pickled events as blank."""
    return value if isinstance(value, str) else ""


class Event:
    def __init__(
        self,
        title: str,
        start_time: str,
        end_time: str,
        location: str,
        url: str,
        description: str,
        event_id: str = None,
    ):
        self.event_id = event_id
        self.title = title
        self.start_time = start_time
        self.end_time = end_time
        self.location = location
        self.url = url
        self.description = description

    def __str__(self):
        date = datetime.datetime.strptime(self.start_time, "%Y-%m-%dT%H:%M:%S")
        title = html.escape(_text(self.title), quote=True)
        location = html.escape(_text(self.location), quote=True)
        url = html.escape(_text(self.url), quote=True)
        return (
            f'<b>{date.strftime("%d.%m")}</b> - {title} @ {location} - '
            f'<a href="{url}">{url}</a>'
        )


class Cache:
    def __init__(self, last_update: datetime, events: list[Event]):
        self.last_update = last_update
        self.events = events

    def update(self, events: list[Event]):
        self.last_update = datetime.datetime.now(datetime.timezone.utc)
        self.events = events
