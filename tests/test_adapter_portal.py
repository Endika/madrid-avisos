import json
import re
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default

import pytest

from madrid_avisos.adapters.http import Response
from madrid_avisos.adapters.portal.client import (
    API,
    CLIENT_ID,
    LOGIN,
    USER_AGENT,
    PortalClient,
    PortalError,
    encode_multipart,
)
from madrid_avisos.adapters.portal.parsing import (
    aviso_from_api,
    error_detail,
    exact_match,
    login_token,
    place_from_api,
)
from madrid_avisos.domain.models import Aviso, Place

from .fakes import FakeMadrid

MAYOR = "Calle Mayor, 26"
GET_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
    "Accept-Language": "es",
    "X-Client-Id": CLIENT_ID,
    "Authorization": "Bearer jwt-1",
}


@dataclass
class Sent:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None


class Scripted:
    def __init__(self, *answers: Response | Exception) -> None:
        self.answers = list(answers)
        self.sent: list[Sent] = []

    def request(self, method, url, *, headers, body=None):
        self.sent.append(Sent(method, url, headers, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(payload: object, status: int = 200) -> Response:
    return Response(status, json.dumps(payload).encode())


def logged_in(*answers: Response | Exception) -> tuple[PortalClient, Scripted]:
    transport = Scripted(
        Response(200), Response(302, headers={"Location": "/?token=jwt-1"}), *answers
    )
    portal = PortalClient(transport, "me@example.org", "s3cret")
    portal.login()
    transport.sent.clear()
    return portal, transport


def multipart_fields(body: bytes, ctype: str) -> dict[str, str]:
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {ctype}\r\n\r\n".encode() + body
    )
    fields = {}
    for part in message.iter_parts():
        payload = part.get_payload(decode=True)
        assert isinstance(payload, bytes)
        fields[str(part.get_param("name", header="content-disposition"))] = payload.decode()
    return fields


def hit(address: str, *, location: bool = True) -> dict[str, object]:
    return {
        "formatted_address": address,
        "location": {"lat": 40.41, "lng": -3.70} if location else None,
    }


@pytest.mark.parametrize("status", [301, 302, 303])
def test_every_redirect_status_can_carry_the_login_token(status):
    assert login_token(Response(status, headers={"Location": "/?token=jwt-1"})) == "jwt-1"


def test_the_login_token_is_found_whatever_the_header_case():
    assert login_token(Response(303, headers={"location": "/?token=jwt-1"})) == "jwt-1"


@pytest.mark.parametrize(
    "res",
    [
        Response(200, b"<p>Credenciales incorrectas</p>"),
        Response(200, headers={"Location": "/?token=jwt-1"}),
        Response(302, headers={"Location": "/login?error=1"}),
        Response(302),
    ],
)
def test_no_redirect_with_a_token_means_no_login(res):
    assert login_token(res) == ""


@pytest.mark.parametrize("address", ["None", "XXXX"])
def test_a_candidate_without_an_address_matches_nothing(address):
    nameless = {"location": {"lat": 40.41, "lng": -3.70}}

    assert exact_match(address, [nameless]) is None


@pytest.mark.parametrize(
    "candidates",
    [
        None,
        [],
        [hit("Calle Mayor, 28")],
        [hit("Calle Mayor, 26 ")],
        [hit(MAYOR, location=False)],
        [hit(MAYOR), hit("calle mayor, 26")],
    ],
    ids=["nothing", "empty", "next-door", "stray-space", "no-location", "two-exact"],
)
def test_the_geocoder_never_guesses(candidates):
    assert exact_match(MAYOR, candidates) is None


def test_a_place_without_answers_has_none_to_send_back():
    assert place_from_api(hit(MAYOR)).data == ()


def test_an_aviso_with_only_a_token_is_all_empty_text():
    assert aviso_from_api({"token": "t1"}) == Aviso("t1", "", "", "", "", "")


def test_an_aviso_falls_back_to_the_fields_the_portal_sometimes_uses_instead():
    aviso = aviso_from_api(
        {"token": "t1", "address_string": MAYOR, "status_node": {"name": "Recibido"}}
    )

    assert (aviso.address, aviso.status_name, aviso.number) == (MAYOR, "Recibido", "")
    assert aviso.is_open


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        (b"[]", "[]"),
        (b'{"a": 1}', "{'a': 1}"),
        (b'[{"code": 1}]', "{'code': 1}"),
        (b'"' + b"x" * 300 + b'"', "x" * 200),
        (b"x" * 300, "x" * 200),
    ],
    ids=["empty-list", "object", "no-description", "long-json", "long-text"],
)
def test_an_error_without_a_description_shows_what_came_back_up_to_200_chars(body, shown):
    assert error_detail(Response(500, body)) == shown


def test_every_comment_gets_its_own_random_boundary():
    first, second = encode_multipart({"a": "1"})[1], encode_multipart({"a": "1"})[1]

    pattern = r"multipart/form-data; boundary=----madrid-avisos-[0-9a-f]{16}"
    assert re.fullmatch(pattern, first)
    assert first != second


def test_a_wrong_password_says_so():
    portal = PortalClient(FakeMadrid(), "me@example.org", "wrong")

    with pytest.raises(PortalError) as err:
        portal.login()

    assert str(err.value) == "login: HTTP 200 no token; wrong email or password?"
    assert err.value.status == 200


def test_a_portal_error_reads_what_status_and_detail():
    err = PortalError("create", 429, "limit")

    assert (str(err), err.status) == ("create: HTTP 429 limit", 429)
    assert str(PortalError("create", 429)) == "create: HTTP 429"


def test_login_loads_the_form_then_posts_the_credentials():
    transport = Scripted(Response(200), Response(302, headers={"Location": "/?token=jwt-1"}))

    PortalClient(transport, "me@example.org", "s3cret").login()

    get, post = transport.sent
    assert (get.method, get.url, get.headers, get.body) == (
        "GET",
        LOGIN,
        {"User-Agent": USER_AGENT},
        None,
    )
    assert (post.method, post.url, post.headers) == (
        "POST",
        LOGIN,
        {"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert post.body == b"user_mail=me%40example.org&password=s3cret"


def test_an_unreachable_portal_fails_the_login_with_status_zero():
    portal = PortalClient(Scripted(OSError("boom")), "me@example.org", "s3cret")

    with pytest.raises(PortalError) as err:
        portal.login()

    assert (str(err.value), err.value.status) == ("login: HTTP 0 network: boom", 0)


def test_before_login_no_credentials_are_sent():
    transport = Scripted(ok([]))

    PortalClient(transport, "me@example.org", "s3cret").my_avisos()

    assert "Authorization" not in transport.sent[0].headers


def test_my_avisos_asks_for_the_street_cleaning_avisos_the_user_owns():
    portal, transport = logged_in(ok([{"token": "t1", "address": MAYOR}]))

    avisos = portal.my_avisos()

    [sent] = transport.sent
    assert (sent.method, sent.headers, sent.body) == ("GET", GET_HEADERS, None)
    assert sent.url == (
        f"{API}/requests?jurisdiction_ids=es.madrid&service_ids=591b126d4e4ea840018b45b6"
        "&own=true&limit=90"
    )
    assert [a.token for a in avisos] == ["t1"]


@pytest.mark.parametrize(
    "raw", [{}, [1], [{"address": MAYOR}]], ids=["object", "not-dicts", "no-token"]
)
def test_a_list_of_avisos_in_another_shape_is_refused(raw):
    portal, _ = logged_in(ok(raw))

    with pytest.raises(PortalError) as err:
        portal.my_avisos()

    assert (str(err.value), err.value.status) == ("my avisos: HTTP 200 unexpected shape", 200)


@pytest.mark.parametrize("status", [300, 404, 500])
def test_any_status_outside_2xx_is_an_error_with_the_portals_description(status):
    portal, _ = logged_in(ok([{"description": "no"}], status))

    with pytest.raises(PortalError) as err:
        portal.my_avisos()

    assert (str(err.value), err.value.status) == (f"my avisos: HTTP {status} no", status)


def test_a_network_failure_mid_run_is_a_portal_error_with_status_zero():
    portal, _ = logged_in(TimeoutError("timed out"))

    with pytest.raises(PortalError) as err:
        portal.my_avisos()

    assert (str(err.value), err.value.status) == ("my avisos: HTTP 0 network: timed out", 0)


def test_an_answer_that_is_not_json_shows_its_first_120_characters():
    portal, _ = logged_in(Response(200, b"x" * 200))

    with pytest.raises(PortalError) as err:
        portal.informant()

    assert str(err.value) == f"informant: HTTP 200 not JSON: '{'x' * 120}'"


def test_a_profile_that_is_not_an_object_is_refused():
    portal, _ = logged_in(ok([]))

    with pytest.raises(PortalError) as err:
        portal.informant()

    assert (str(err.value), err.value.status) == ("informant: HTTP 200 unexpected shape", 200)


def test_a_404_on_lookup_means_the_portal_lost_the_aviso():
    portal, _ = logged_in(ok([{"code": 404, "description": "Object not found"}], 404))

    assert portal.lookup("t1") is None


def test_any_other_failure_on_lookup_is_not_swallowed():
    portal, _ = logged_in(ok([{"description": "boom"}], 500))

    with pytest.raises(PortalError) as err:
        portal.lookup("t1")

    assert str(err.value) == "aviso: HTTP 500 boom"


@pytest.mark.parametrize("raw", [[], {"x": 1}, [{"x": 1}], [1]])
def test_an_answer_that_is_no_aviso_looks_up_as_none(raw):
    portal, _ = logged_in(ok(raw))

    assert portal.lookup("t1") is None


def test_locate_asks_the_geocoder_for_the_exact_address():
    portal, transport = logged_in(
        ok([{**hit(MAYOR), "data": [{"question": {"id": "q"}, "value": 1}]}])
    )

    place = portal.locate(MAYOR)

    assert place == Place(MAYOR, 40.41, -3.70, (("q", 1),))
    assert transport.sent[0].url == (
        f"{API}/location-additional-data?jurisdiction_element_id=5e5a3f17179796a7cbb93934"
        "&formatted_address=Calle+Mayor%2C+26"
    )


@pytest.mark.parametrize(
    ("raw", "found"),
    [
        (None, "[]"),
        ([], "[]"),
        ([{"formatted_address": "Calle Mayor, 28"}, {}], "['Calle Mayor, 28', None]"),
    ],
)
def test_locate_names_what_the_geocoder_offered_instead(raw, found):
    portal, _ = logged_in(ok(raw))

    with pytest.raises(PortalError) as err:
        portal.locate(MAYOR)

    assert str(err.value) == f"locate 'Calle Mayor, 26': HTTP 200 no single exact match: {found}"
    assert err.value.status == 200


PLACE = Place(MAYOR, 40.41, -3.70, (("q-via", "Calle"),))


def create(portal: PortalClient) -> Aviso:
    return portal.create(
        PLACE, problem="Suciedad", description="Sucia.", informant={"first_name": "Ana"}
    )


def test_create_posts_the_whole_complaint_and_returns_the_aviso_as_the_portal_reads_it():
    portal, transport = logged_in(
        ok([{"token": "t9", "service_request_id": "77"}]),
        ok([{"token": "t9", "service_request_id": "77", "address": MAYOR}]),
    )

    created = create(portal)

    post, lookup = transport.sent
    assert (post.method, post.url) == ("POST", f"{API}/requests?jurisdiction_id=es.madrid")
    assert post.headers == {**GET_HEADERS, "Content-Type": "application/json"}
    assert json.loads(post.body or b"") == {
        "service_id": "591b126d4e4ea840018b45b6",
        "description": "Sucia.",
        "address_string": MAYOR,
        "lat": 40.41,
        "long": -3.70,
        "public": True,
        "additionalData": [{"question": "6422b7d4a95195461e8b459e", "value": "Suciedad"}],
        "location_additional_data": [{"question": "q-via", "value": "Calle"}],
        "device_id": "5922d3a24e4ea82f178b4567",
        "device_type": "5922d3a24e4ea82f178b4567",
        "jurisdiction_id": "es.madrid",
        "first_name": "Ana",
    }
    assert lookup.url == f"{API}/requests/t9"
    assert created == Aviso("t9", "77", MAYOR, "", "", "")


@pytest.mark.parametrize(
    ("made", "number"),
    [
        (ok([{"token": "t9", "service_request_id": "77"}]), "77"),
        (ok({"token": "t9"}), ""),
    ],
    ids=["list", "bare-object"],
)
def test_an_aviso_that_cannot_be_read_back_yet_is_tracked_as_just_opened(made, number):
    portal, _ = logged_in(made, ok([{"description": "later"}], 404))

    assert create(portal) == Aviso("t9", number, MAYOR, "initial_node", "", "")


@pytest.mark.parametrize("raw", [[], [{"x": "y" * 200}], {"x": 1}])
def test_a_creation_answer_without_a_token_shows_its_first_120_characters(raw):
    portal, _ = logged_in(ok(raw))

    with pytest.raises(PortalError) as err:
        create(portal)

    assert (str(err.value), err.value.status) == (
        f"create: HTTP 200 no token in {str(raw)[:120]}",
        200,
    )


def test_a_comment_posts_a_multipart_form_with_the_token_and_text():
    portal, transport = logged_in(Response(200))

    portal.comment(Aviso("t1", "", MAYOR, "", "", ""), "Sigue.")

    [sent] = transport.sent
    assert (sent.method, sent.url) == (
        "POST",
        f"{API}/requests_comments?jurisdiction_id=es.madrid",
    )
    ctype = sent.headers["Content-Type"]
    assert {**sent.headers, "Content-Type": "-"} == {**GET_HEADERS, "Content-Type": "-"}
    assert multipart_fields(sent.body or b"", ctype) == {"description": "Sigue.", "token": "t1"}


def test_a_refused_comment_says_so():
    portal, _ = logged_in(Response(500, b"boom"))

    with pytest.raises(PortalError) as err:
        portal.comment(Aviso("t1", "", MAYOR, "", "", ""), "Sigue.")

    assert str(err.value) == "comment: HTTP 500 boom"


def test_a_failed_geocoding_names_the_address_asked():
    portal, _ = logged_in(ok([{"description": "Object not found"}], 404))

    with pytest.raises(PortalError) as err:
        portal.locate(MAYOR)

    assert str(err.value) == "locate 'Calle Mayor, 26': HTTP 404 Object not found"


def test_a_refused_creation_says_create():
    portal, _ = logged_in(ok([{"description": "limit"}], 429))

    with pytest.raises(PortalError) as err:
        create(portal)

    assert (str(err.value), err.value.status) == ("create: HTTP 429 limit", 429)
