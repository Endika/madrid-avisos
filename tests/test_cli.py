from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest

from madrid_avisos.cli.main import main

from .fakes import FakeMadrid

MAYOR = "Calle Mayor, 26"
PEZ = "Calle del Pez, 24"
TOLEDO = "Calle de Toledo, 29"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "credentials").write_text("email=me@example.org\npassword=s3cret\n")
    (tmp_path / "config.toml").write_text(
        f'streets = ["{MAYOR}", "{PEZ}", "{TOLEDO}"]\n'
        "[aviso]\n"
        'description = "Calle llena de basura."\n'
        'followup = "Sigue sucia."\n'
        "[slack]\n"
        'token = "xoxb-1"\nchannel = "C1"\n'
    )
    return tmp_path


@pytest.fixture
def madrid() -> FakeMadrid:
    fake = FakeMadrid()
    for street in (MAYOR, PEZ, TOLEDO):
        fake.place(street)
    return fake


def tick(home: Path, madrid: FakeMadrid, *extra: str) -> int:
    return main(["--config", str(home / "config.toml"), *extra], transport=madrid)


@pytest.fixture
def bare_root_logger():
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield root
    root.handlers[:] = handlers
    root.setLevel(level)


def lookups(madrid: FakeMadrid) -> list[str]:
    return [p for m, p, _ in madrid.calls if m == "GET" and p.startswith("/requests/")]


def slack_text(madrid: FakeMadrid) -> str:
    return str(madrid.posted("slack")[-1]["text"])


def state(home: Path) -> dict[str, str]:
    return dict(json.loads((home / "state.json").read_text()))


def test_first_morning_adopts_open_avisos_on_the_same_street_and_opens_the_rest(home, madrid):
    pez = madrid.add("Calle del Pez, 26")
    old_toledo = madrid.add("Calle de Toledo, 41", requested="2026-09-26T09:00:00+00:00")
    new_toledo = madrid.add("Calle de Toledo, 27", requested="2026-09-26T11:00:00+00:00")

    assert tick(home, madrid) == 0

    [created] = madrid.posted("/requests")
    assert created["address_string"] == MAYOR
    assert created["description"] == "Calle llena de basura."
    assert created["additionalData"] == [
        {"question": "6422b7d4a95195461e8b459e", "value": "Suciedad"}
    ]
    assert created["location_additional_data"] == [
        {"question": "q-via", "value": "Calle"},
        {"question": "q-cp", "value": 28001},
    ]
    assert (created["first_name"], created["email"]) == ("Ana", "me@example.org")
    assert lookups(madrid) == [f"/requests/{madrid.avisos[-1]['token']}"]
    comments = {c["token"]: c["description"] for c in madrid.posted("/requests_comments")}
    assert comments == {pez["token"]: "Sigue sucia.", new_toledo["token"]: "Sigue sucia."}
    assert old_toledo["token"] not in comments
    assert state(home) == {
        MAYOR: madrid.avisos[-1]["token"],
        PEZ: pez["token"],
        TOLEDO: new_toledo["token"],
    }
    text = slack_text(madrid)
    assert f"{MAYOR}: aviso nuevo #{madrid.avisos[-1]['service_request_id']}" in text
    assert f"{PEZ}: comentado #{pez['service_request_id']} (Asignado)" in text


def test_a_closed_aviso_is_replaced_and_its_closing_reported(home, madrid):
    aviso = madrid.add(PEZ)
    tick(home, madrid)
    aviso["status_node_type"] = "final_ok_node"
    aviso["status_node"] = {"visible_name": "Resuelto"}
    madrid.calls.clear()

    tick(home, madrid)

    addresses = [c["address_string"] for c in madrid.posted("/requests")]
    assert PEZ in addresses
    assert state(home)[PEZ] != aviso["token"]
    assert f"el anterior #{aviso['service_request_id']} se cerró: Resuelto" in slack_text(madrid)


def test_a_refused_creation_fails_loudly_without_stopping_the_other_streets(home, madrid):
    madrid.add(PEZ)
    madrid.create_status = 429

    assert tick(home, madrid) == 1

    text = slack_text(madrid)
    assert f"{MAYOR}: ERROR" in text
    assert "HTTP 429" in text
    assert f"{PEZ}: comentado" in text
    assert MAYOR not in state(home)


def test_a_wrong_password_is_reported_to_slack(home, madrid):
    madrid.password = "changed"

    assert tick(home, madrid) == 1

    assert "no se ha podido empezar" in slack_text(madrid)
    assert not (home / "state.json").exists()


def test_dry_run_sends_nothing_and_keeps_no_state(home, madrid, capsys):
    madrid.add(PEZ)

    assert tick(home, madrid, "--dry-run") == 0

    assert [m for m, _, _ in madrid.calls] == ["GET"] * len(madrid.calls)
    assert not (home / "state.json").exists()
    out = capsys.readouterr().out
    assert "simulado, no se ha enviado nada" in out
    assert f"{MAYOR}: aviso nuevo, simulado" in out


def test_missing_credentials_stop_before_touching_the_network(home, madrid):
    (home / "credentials").unlink()

    assert tick(home, madrid) == 2

    assert madrid.calls == []


def test_a_slack_refusal_keeps_the_state_but_exits_non_zero(home, madrid):
    madrid.slack_ok = False

    assert tick(home, madrid) == 1

    assert (home / "state.json").exists()


def test_a_page_that_is_not_json_is_reported_not_a_crash(home, madrid):
    madrid.html_on = "/me"

    assert tick(home, madrid) == 1

    assert "not JSON" in slack_text(madrid)


def test_a_corrupt_state_file_is_reported_before_sending_anything(home, madrid):
    (home / "state.json").write_text("{nope")

    assert tick(home, madrid) == 1

    assert not madrid.posted("/requests")
    assert "no se ha podido empezar" in slack_text(madrid)


def test_an_aviso_created_but_not_yet_readable_is_tracked_not_failed(home, madrid):
    madrid.hide_new = True

    assert tick(home, madrid) == 0

    assert len(madrid.posted("/requests")) == 3
    assert set(state(home).values()) == {a["token"] for a in madrid.avisos}
    assert "ERROR" not in slack_text(madrid)


def test_a_tracked_aviso_off_the_list_is_looked_up_before_opening_another(home, madrid):
    aviso = madrid.add(PEZ)
    tick(home, madrid)
    madrid.unlisted.add(aviso["token"])
    madrid.calls.clear()

    tick(home, madrid)

    assert PEZ not in [c["address_string"] for c in madrid.posted("/requests")]
    assert aviso["token"] in [c["token"] for c in madrid.posted("/requests_comments")]


def test_dry_run_names_the_closed_aviso_it_would_replace(home, madrid, capsys):
    aviso = madrid.add(PEZ)
    tick(home, madrid)
    aviso["status_node_type"] = "final_ok_node"
    aviso["status_node"] = {"visible_name": "Resuelto"}
    capsys.readouterr()

    tick(home, madrid, "--dry-run")

    number = aviso["service_request_id"]
    out = capsys.readouterr().out
    assert f"{PEZ}: aviso nuevo, el anterior #{number} se cerró: Resuelto; simulado" in out


def test_a_street_already_tracked_and_listed_is_not_looked_up_again(home, madrid):
    for street in (MAYOR, PEZ, TOLEDO):
        madrid.add(street)
    tick(home, madrid)
    madrid.calls.clear()

    tick(home, madrid)

    assert lookups(madrid) == []


def test_a_comment_handed_over_from_a_closed_aviso_names_the_closed_one(home, madrid):
    closed = madrid.add(PEZ, status="final_ok_node")
    adopted = madrid.add("Calle del Pez, 30")
    (home / "state.json").write_text(json.dumps({PEZ: closed["token"]}))

    tick(home, madrid)

    assert (
        f"{PEZ}: comentado #{adopted['service_request_id']} (Asignado), "
        f"el anterior #{closed['service_request_id']} se cerró: Cerrado"
    ) in slack_text(madrid)


def test_dry_run_says_which_comment_it_would_send(home, madrid, capsys):
    aviso = madrid.add(PEZ)

    tick(home, madrid, "--dry-run")

    number = aviso["service_request_id"]
    assert f"{PEZ}: comentado #{number} (Asignado), simulado" in capsys.readouterr().out


def test_the_message_goes_to_the_configured_channel_with_the_configured_token(home, madrid):
    tick(home, madrid)

    assert madrid.posted("slack")[-1]["channel"] == "C1"


def test_a_wrong_slack_token_is_a_failure(home, madrid):
    madrid.slack_token = "xoxb-other"

    assert tick(home, madrid) == 1


def test_the_help_names_the_program_and_both_flags(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--help"])

    out = capsys.readouterr().out
    assert stop.value.code == 0
    assert out.startswith("usage: madrid-avisos ")
    assert "--config CONFIG" in out
    assert re.search(r"--dry-run\s+log in and look, but send nothing\n", out)


def test_the_config_is_required(capsys):
    with pytest.raises(SystemExit) as stop:
        main([])

    assert stop.value.code == 2
    assert "the following arguments are required: --config" in capsys.readouterr().err


def test_a_config_that_does_not_load_is_logged_as_the_error_alone(home, madrid, caplog):
    (home / "credentials").unlink()

    tick(home, madrid)

    [message] = caplog.messages
    assert message.startswith("credentials: ")


def test_logging_shows_info_with_time_and_level(home, madrid, bare_root_logger):
    bare_root_logger.handlers.clear()

    tick(home, madrid)

    [handler] = bare_root_logger.handlers
    assert bare_root_logger.level == logging.INFO
    assert handler.formatter is not None
    assert handler.formatter._fmt == "%(asctime)s %(levelname)s %(message)s"
