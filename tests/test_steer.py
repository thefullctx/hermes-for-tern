"""Send now: a follow-up joins the running turn, and is never lost or sent twice."""

import asyncio

import pytest
from test_app import app
from test_gateway_bridge import Wire

from hermes_for_tern.gateway_bridge import Adapter
from hermes_for_tern.messages import ImageRef, Message
from hermes_for_tern.rpc import RpcError
from hermes_for_tern.transcript import markdown
from hermes_for_tern.views import view

IMAGE = ImageRef("a" * 64, "shot.png", "image/png", 1, 1, 1)
GATEWAY = {"text": "use uv", "execution_generation": 3, "authority_epoch": 1}


def working(*queued):
    instance = app()
    instance.state.session_id = "live"
    instance.state.ready = True
    instance.state.begin("first")
    for message in queued:
        instance.state.queue(message)
    return instance


def answer(instance, result=None, error=None):
    future = next(f for m, _, f in reversed(instance.backend.requests) if m == "session.steer")
    future.set_exception(error) if error else future.set_result(result)
    instance.check_requests()


def complete(instance):
    instance.backend.events.put(
        {"method": "event", "params": {"session_id": "live", "type": "message.complete", "payload": {}}}
    )
    instance.read_backend()


def sent(instance, method="prompt.submit"):
    return [params["text"] for name, params, _ in instance.backend.requests if name == method]


def texts(instance):
    return [message.text for message in instance.state.queued]


def notices(instance):
    return [row.text for row in instance.state.rows if row.kind == "notice"]


def nodes(instance):
    from pathlib import Path

    from tern_sdk.reconcile import View

    from hermes_for_tern.editor import Draft

    noop = lambda *_: None  # noqa: E731
    return View.build(
        view(instance.state, Draft(), Draft(), Path("/p"), *[noop] * 5, unqueue=noop, send_now=noop)
    ).nodes()


def test_send_now_steers_the_running_turn():
    instance = working("use uv")
    instance.steer_queued(0)
    assert instance.backend.requests[-1][:2] == ("session.steer", {"session_id": "live", "text": "use uv"})
    assert texts(instance) == ["use uv"]
    answer(instance, {"status": "queued", "text": "use uv"})
    assert not instance.state.queued
    assert [row.text for row in instance.state.rows if row.kind == "steer"] == ["use uv"]
    complete(instance)
    assert not sent(instance)


def test_the_turn_ending_while_it_is_sent_does_not_send_it_twice():
    instance = working("use uv", "then push")
    instance.steer_queued(0)
    complete(instance)
    assert not sent(instance)
    answer(instance, {"status": "queued", "text": "use uv"})
    assert sent(instance) == ["then push"]


@pytest.mark.parametrize("result", [{"status": "rejected", "text": "use uv"},
                                    {**GATEWAY, "status": "rejected", "delivered": False}])  # fmt: skip
def test_a_rejected_steer_is_sent_as_a_normal_prompt_once(result):
    instance = working("use uv")
    instance.steer_queued(0)
    complete(instance)
    answer(instance, result)
    assert sent(instance) == ["use uv"] and not instance.state.queued


def test_a_steer_hermes_may_already_have_waits_for_review():
    instance = working("use uv")
    instance.steer_queued(0)
    complete(instance)
    answer(instance, {**GATEWAY, "status": "rejected"})
    assert not sent(instance)
    assert texts(instance) == ["use uv"] and instance.state.queue_paused
    assert "may already have it" in notices(instance)[-1]


def test_a_failed_steer_stays_queued_and_is_sent_when_the_turn_ends():
    instance = working("use uv")
    instance.steer_queued(0)
    answer(instance, error=RpcError({"code": 5000, "message": "steer failed"}))
    assert texts(instance) == ["use uv"] and "steer failed" in notices(instance)[-1]
    assert not [row for row in instance.state.rows if row.kind == "error"]
    complete(instance)
    assert sent(instance) == ["use uv"]


def test_a_hermes_without_steer_says_so_plainly():
    instance = working("use uv")
    instance.steer_queued(0)
    answer(instance, error=RpcError({"code": -32601, "message": "unknown method"}))
    assert texts(instance) == ["use uv"] and "This Hermes cannot" in notices(instance)[-1]


def test_an_unanswered_steer_is_never_sent_again_by_itself():
    instance = working("use uv")
    instance.steer_queued(0)
    instance.pending = [(method, future, 0.0) for method, future, _ in instance.pending]
    instance.check_requests()
    assert instance.state.queue_paused and texts(instance) == ["use uv"]
    complete(instance)
    assert not sent(instance)


def test_a_disconnect_during_send_now_keeps_the_message_paused():
    instance = working("use uv")
    instance.steer_queued(0)
    instance.fail("gone")
    assert texts(instance) == ["use uv"] and instance.state.queue_paused
    assert instance.state.steering is None
    assert any("may already have it" in text for text in notices(instance))


def test_reconnecting_during_send_now_says_hermes_may_already_have_it(monkeypatch):
    instance = working("use uv")
    instance.state.stored_session_id = "stored"
    instance.state.connection = "connected"
    instance.steer_queued(0)
    monkeypatch.setattr("hermes_for_tern.app.Backend", lambda *_: instance.backend)
    instance.reconnect()
    assert texts(instance) == ["use uv"] and instance.state.queue_paused
    assert any("may already have it" in text for text in notices(instance))


def test_a_message_discarded_while_it_is_sent_is_not_called_queued():
    instance = working("use uv")
    instance.steer_queued(0)
    instance.state.queued.clear()
    answer(instance, error=RpcError({"code": 5000, "message": "steer failed"}))
    assert not notices(instance) and not sent(instance)


def test_only_one_message_is_sent_now_at_a_time_and_it_cannot_be_taken_back():
    instance = working("use uv", "then push")
    instance.steer_queued(0)
    instance.steer_queued(1)
    instance.state.unqueue(0)
    assert sent(instance, "session.steer") == ["use uv"]
    assert texts(instance) == ["use uv", "then push"]


def test_a_message_written_while_one_is_being_sent_waits_behind_it():
    instance = working("use uv")
    instance.steer_queued(0)
    complete(instance)
    instance.submit("and then this")
    assert not sent(instance) and texts(instance) == ["use uv", "and then this"]


def test_a_message_with_images_offers_no_send_now():
    instance = working("use uv", Message("look", (IMAGE,)))
    drawn = nodes(instance)
    assert "dock.queued-0.now" in drawn and "dock.queued-1.now" not in drawn
    instance.steer_queued(1)
    assert not sent(instance, "session.steer")


def test_send_now_is_only_offered_while_hermes_works():
    instance = working("use uv")
    instance.state.busy = False
    instance.state.queue_paused = True
    assert "dock.queued-0.now" not in nodes(instance)
    instance.steer_queued(0)
    assert not sent(instance, "session.steer")


def test_the_steer_command_goes_ahead_of_the_queue():
    instance = working("then push")
    instance.submit("/steer use uv")
    assert sent(instance, "session.steer") == ["use uv"]
    assert texts(instance) == ["use uv", "then push"] and not instance.draft.text


def test_the_steer_command_returns_its_text_when_hermes_is_idle():
    instance = working()
    instance.state.busy = False
    instance.submit("/steer use uv")
    assert instance.draft.text == "use uv" and not sent(instance, "session.steer")


def test_a_steered_message_is_drawn_in_the_turn_and_exported():
    instance = working("use uv")
    instance.steer_queued(0)
    answer(instance, {"status": "queued"})
    drawn = nodes(instance)
    row = next(row for row in instance.state.rows if row.kind == "steer")
    assert drawn[f"main.canvas.r1.{row.key}"].wire()["p"]["role"] == "message-user"
    assert "use uv" in markdown(instance.state)


def run(coroutine):
    return asyncio.run(coroutine)


def test_the_gateway_steers_the_exact_turn_it_started():
    wire = Wire([{"status": "started", "admission_id": "own"},
                 {"status": "started", "execution_generation": 9},
                 {"status": "queued", "text": "use uv"}])  # fmt: skip
    adapter = Adapter(wire)
    run(adapter.request("prompt.submit", {"session_id": "s", "text": "first"}))
    run(adapter.request("session.steer", {"session_id": "s", "text": "use uv"}))
    assert wire.calls[-1] == (
        "session.steer",
        {"session_id": "s", "text": "use uv", "execution_generation": 9},
    )


def test_the_gateway_does_not_steer_a_turn_that_is_over():
    wire = Wire([{"status": "started", "admission_id": "own"}, {"status": "terminal"}])
    adapter = Adapter(wire)
    run(adapter.request("prompt.submit", {"session_id": "s", "text": "first"}))
    result = run(adapter.request("session.steer", {"session_id": "s", "text": "use uv"}))
    assert result["status"] == "rejected" and result["delivered"] is False


def test_the_gateway_does_not_steer_someone_elses_turn():
    wire = Wire([{"status": "queued", "admission_id": "own"}, {"status": "queued"}])
    adapter = Adapter(wire)
    run(adapter.request("prompt.submit", {"session_id": "s", "text": "first"}))
    with pytest.raises(RpcError, match="not started"):
        run(adapter.request("session.steer", {"session_id": "s", "text": "use uv"}))


def test_a_resumed_turn_is_steered_by_the_generation_the_session_reports():
    adapter = Adapter(wire := Wire([{"status": "queued"}]))
    adapter.sessions["s"] = {"execution_generation": 4, "status": "idle"}
    run(adapter.request("session.steer", {"session_id": "s", "text": "use uv"}))
    assert wire.calls == [("session.steer", {"session_id": "s", "text": "use uv", "execution_generation": 4})]
