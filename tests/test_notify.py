import asyncio
import threading

from musegadget import notify


class FakeSession:
    def __init__(self, fail=False, registered=True):
        self.sent, self.chats, self.fail = [], [], fail
        self.registered_at = 1.0 if registered else None
        self.done = threading.Event()

    async def send_chat(self, message, session_id=None):
        self.sent.append(message)
        self.chats.append(session_id)
        self.done.set()
        if self.fail:
            raise ConnectionError("gone")
        return {"message_id": "m1"}


def _with_loop(session, body):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    notify.attach(loop, session)
    try:
        return body()
    finally:
        notify.detach(session)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()


def test_send_needs_a_registered_session():
    assert notify.send("hi") is False
    session = FakeSession(registered=False)
    assert _with_loop(session, lambda: notify.send("hi")) is False and session.sent == []


def test_send_from_another_thread_posts_on_the_loop():
    session = FakeSession()

    def body():
        assert notify.send("hello") is True
        assert session.done.wait(2)
    _with_loop(session, body)
    assert session.sent == ["hello"] and session.chats == [None]


def test_send_to_a_side_chat():
    session = FakeSession()

    def body():
        assert notify.send("hello", chat="side-1") is True
        assert session.done.wait(2)
    _with_loop(session, body)
    assert session.chats == ["side-1"]


def test_send_reports_failures():
    session, errors = FakeSession(fail=True), []
    got = threading.Event()

    def on_error(text):
        errors.append(text)
        got.set()

    def body():
        assert notify.send("x", on_error) is True
        assert got.wait(2)
    _with_loop(session, body)
    assert "ConnectionError" in errors[0]


def test_detach_only_its_own_session():
    loop = asyncio.new_event_loop()
    first, second = FakeSession(), FakeSession()
    notify.attach(loop, first)
    notify.detach(second)
    assert notify._targets[None][1] is first
    notify.detach(first)
    assert notify._targets == {}
    loop.close()


def test_compose_appends_detail_and_caps_length():
    assert notify.compose(" done ", {"a": "中"}) == 'done\n{"a":"中"}'
    long = notify.compose("x" * 10_000)
    assert len(long) == notify.MAX_CHARS and long.endswith("…")
