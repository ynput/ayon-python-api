"""Responses of 'enroll_event_job'. Does not require running AYON server."""
import pytest

from ayon_api.exceptions import (
    HTTPRequestError,
    ServerError,
    UnauthorizedError,
)
from ayon_api.server_api import ServerAPI
from ayon_api.utils import RestApiResponse

from .fake_transfer import FakeResponse


def _con_returning(monkeypatch, response):
    con = ServerAPI("http://localhost:0", create_session=False)
    monkeypatch.setattr(
        con, "get_server_version_tuple", lambda: (1, 17, 10, "", "")
    )
    monkeypatch.setattr(con, "post", lambda *args, **kwargs: response)
    return con


def _enroll(con):
    return con.enroll_event_job("test.source", "test.target", "svc-a")


def test_enroll_returns_created_job(monkeypatch):
    data = {
        "id": "abc",
        "dependsOn": "def",
        "hash": "ghi",
        "status": "pending",
    }
    con = _con_returning(
        monkeypatch, RestApiResponse(FakeResponse(200, json_data=data))
    )
    assert _enroll(con) == data


@pytest.mark.parametrize("status_code", [204, 503])
def test_enroll_returns_none_without_job(monkeypatch, status_code):
    con = _con_returning(
        monkeypatch, RestApiResponse(FakeResponse(status_code))
    )
    assert _enroll(con) is None


@pytest.mark.parametrize("status_code", [400, 403, 500, 502])
def test_enroll_raises_on_error_status(monkeypatch, status_code):
    con = _con_returning(
        monkeypatch,
        RestApiResponse(FakeResponse(
            status_code, json_data={"code": status_code, "detail": "Error"}
        )),
    )
    with pytest.raises(HTTPRequestError):
        _enroll(con)


def test_enroll_raises_on_invalid_api_key(monkeypatch):
    con = _con_returning(
        monkeypatch,
        RestApiResponse(FakeResponse(
            401, json_data={"code": 401, "detail": "Invalid API key"}
        )),
    )
    with pytest.raises(UnauthorizedError):
        _enroll(con)


def test_enroll_raises_when_server_is_not_reachable(monkeypatch):
    # '_do_rest_request' returns this when the connection fails
    con = _con_returning(
        monkeypatch,
        RestApiResponse(
            None,
            {"detail": "AYON api error: Unable to connect the server."},
        ),
    )
    with pytest.raises(ServerError):
        _enroll(con)
