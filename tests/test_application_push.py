import logging
from collections.abc import Mapping

from madrid_avisos.adapters.portal.client import PortalClient
from madrid_avisos.application.push import Complaint, run
from madrid_avisos.application.report import aborted
from madrid_avisos.domain.models import Aviso, Place

from .fakes import FakeMadrid

MAYOR = "Calle Mayor, 26"
COMPLAINT = Complaint("Suciedad", "Sucia.", "Sigue.")


class Store:
    def __init__(self, load_error: Exception | None = None, save_error: Exception | None = None):
        self.load_error = load_error
        self.save_error = save_error

    def load(self) -> dict[str, str]:
        if self.load_error:
            raise self.load_error
        return {}

    def save(self, state: Mapping[str, str]) -> None:
        if self.save_error:
            raise self.save_error


class MutePortal:
    """Fails the way some exceptions do: with no message at all."""

    def login(self) -> None:
        pass

    def my_avisos(self) -> list[Aviso]:
        return []

    def informant(self) -> dict[str, object]:
        return {}

    def lookup(self, token: str) -> Aviso | None:
        return None

    def locate(self, address: str) -> Place:
        raise RuntimeError()

    def create(self, place: Place, **_: object) -> Aviso:
        raise NotImplementedError

    def comment(self, aviso: Aviso, text: str) -> None:
        raise NotImplementedError


def test_a_run_that_cannot_start_reports_the_exception_type_when_it_has_no_message(caplog):
    portal = PortalClient(FakeMadrid(), "me@example.org", "s3cret")

    text, ok = run(portal, Store(load_error=RuntimeError()), [MAYOR], COMPLAINT, dry_run=False)

    assert (text, ok) == (aborted("RuntimeError"), False)
    assert caplog.messages == ["run aborted"]


def test_a_street_that_fails_without_a_message_is_reported_by_exception_type(caplog):
    text, ok = run(MutePortal(), Store(), [MAYOR], COMPLAINT, dry_run=False)

    assert (text, ok) == (f"Avisos de limpieza\n• {MAYOR}: ERROR, RuntimeError", False)
    assert caplog.messages == [f"{MAYOR} failed"]


def test_a_state_that_cannot_be_saved_is_reported_and_fails_the_run(caplog):
    madrid = FakeMadrid()
    madrid.place(MAYOR)
    portal = PortalClient(madrid, "me@example.org", "s3cret")

    with caplog.at_level(logging.ERROR):
        text, ok = run(
            portal, Store(save_error=OSError("disk full")), [MAYOR], COMPLAINT, dry_run=False
        )

    assert ok is False
    assert text.startswith(f"Avisos de limpieza\n• {MAYOR}: aviso nuevo #")
    assert text.endswith(
        ")\nERROR: no se ha podido guardar el estado (disk full); mañana puede duplicar."
    )
    assert caplog.messages == ["could not save state: disk full"]
