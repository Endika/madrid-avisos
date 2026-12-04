from pathlib import Path

import pytest

from madrid_avisos.config import ConfigError, load, read_credentials

MINIMAL = 'streets = ["Calle Mayor, 26"]\n[aviso]\ndescription = "Sucia."\n'


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_a_minimal_config_gets_its_defaults(tmp_path):
    config = load(write(tmp_path, MINIMAL))

    assert config.streets == ("Calle Mayor, 26",)
    assert config.problem == "Suciedad"
    assert config.description == config.followup == "Sucia."
    assert config.credentials == tmp_path / "credentials"
    assert config.state == tmp_path / "state.json"
    assert (config.slack_token, config.slack_channel) == ("", "")


def test_every_setting_can_be_given(tmp_path):
    config = load(
        write(
            tmp_path,
            'streets = ["Calle Mayor, 26", "Calle del Pez, 24"]\n'
            'credentials = "secrets/login"\n'
            'state = "/var/lib/avisos.json"\n'
            "[aviso]\n"
            'problem = "Basura"\n'
            'description = "  Sucia.  "\n'
            'followup = "  Sigue.  "\n'
            "[slack]\n"
            'token = "xoxb-1"\n'
            'channel = "C1"\n',
        )
    )

    assert config.streets == ("Calle Mayor, 26", "Calle del Pez, 24")
    assert config.credentials == tmp_path / "secrets" / "login"
    assert config.state == Path("/var/lib/avisos.json")
    assert (config.problem, config.description, config.followup) == ("Basura", "Sucia.", "Sigue.")
    assert (config.slack_token, config.slack_channel) == ("xoxb-1", "C1")


def test_a_missing_file_names_the_path(tmp_path):
    path = tmp_path / "nope.toml"

    with pytest.raises(ConfigError) as err:
        load(path)

    assert str(err.value).startswith(f"{path}: ")


def test_invalid_toml_names_the_path(tmp_path):
    path = write(tmp_path, "streets = [")

    with pytest.raises(ConfigError) as err:
        load(path)

    assert str(err.value).startswith(f"{path}: ")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('[aviso]\ndescription = "Sucia."\n', "`streets` is empty"),
        ('streets = []\n[aviso]\ndescription = "Sucia."\n', "`streets` is empty"),
        (
            'streets = ["Calle Mayor, 26", "CALLE MAYOR, 26"]\n[aviso]\ndescription = "Sucia."\n',
            "`streets` has duplicates",
        ),
        ('streets = ["Calle Mayor, 26"]\n', "`aviso.description` is required"),
        (
            'streets = ["Calle Mayor, 26"]\n[aviso]\ndescription = "  "\n',
            "`aviso.description` is required",
        ),
    ],
    ids=["no-streets", "empty-streets", "duplicates", "no-description", "blank-description"],
)
def test_a_config_that_cannot_work_says_what_is_wrong(tmp_path, text, problem):
    path = write(tmp_path, text)

    with pytest.raises(ConfigError) as err:
        load(path)

    assert str(err.value) == f"{path}: {problem}"


def test_credentials_are_read_from_their_lines(tmp_path):
    path = tmp_path / "credentials"
    path.write_text("noise\nemail= me@example.org \npassword=a=b c\n")

    assert read_credentials(path) == ("me@example.org", "a=b c")


@pytest.mark.parametrize(
    "text", ["password=x\n", "email=me@example.org\n", "email=  \npassword=x\n"]
)
def test_credentials_need_both_lines(tmp_path, text):
    path = tmp_path / "credentials"
    path.write_text(text)

    with pytest.raises(ConfigError) as err:
        read_credentials(path)

    assert str(err.value) == f"{path}: needs `email=` and `password=` lines"


def test_unreadable_credentials_say_so(tmp_path):
    with pytest.raises(ConfigError) as err:
        read_credentials(tmp_path / "nope")

    assert str(err.value).startswith("credentials: ")
