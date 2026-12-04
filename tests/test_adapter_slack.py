import logging

from madrid_avisos.adapters.http import Response
from madrid_avisos.adapters.notify.slack import Slack

from .fakes import FakeMadrid


class Answers:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.body = body
        self.status = status

    def request(self, method, url, *, headers, body=None):
        return Response(self.status, self.body)


def test_a_refusal_logs_slacks_error_code_not_the_whole_reply(caplog):
    madrid = FakeMadrid(slack_ok=False)

    with caplog.at_level(logging.ERROR):
        assert not Slack(madrid, "xoxb-1", "C1").send("hola")

    assert caplog.messages == ["Slack answered an error: bad"]


def test_json_that_is_not_an_object_is_a_failure(caplog):
    with caplog.at_level(logging.ERROR):
        assert not Slack(Answers(b"[]", 502), "xoxb-1", "C1").send("hola")

    assert caplog.messages == ["Slack answered HTTP 502 with JSON that is not an object"]


def test_an_answer_that_is_not_json_is_a_failure(caplog):
    with caplog.at_level(logging.ERROR):
        assert not Slack(Answers(b"<html>", 502), "xoxb-1", "C1").send("hola")

    assert caplog.messages == ["Slack answered HTTP 502 with no JSON"]


def test_an_unreachable_slack_is_a_failure(caplog):
    madrid = FakeMadrid(network_down_on="slack")

    with caplog.at_level(logging.ERROR):
        assert not Slack(madrid, "xoxb-1", "C1").send("hola")

    assert caplog.messages == ["Slack is unreachable: slack down"]
