from __future__ import annotations

import functools
import os
import re
import datetime
from dataclasses import dataclass
import copy
import logging
import json
import ssl
import uuid
import string
import platform
import traceback
import collections
import itertools
from urllib.parse import urlparse, urlencode, ParseResult
import typing
from typing import Any, Iterable
import warnings
from enum import IntEnum

import requests
import unidecode

from .constants import (
    SERVER_TIMEOUT_ENV_KEY,
    DEFAULT_VARIANT_ENV_KEY,
    SITE_ID_ENV_KEY,
)
from .exceptions import (
    UrlError,
    UrlNotReached,
    ServerError,
    UnauthorizedError,
    HTTPRequestError,
    RequestsJSONDecodeError,
)

try:
    from http import HTTPStatus
except ImportError:
    HTTPStatus = None


if typing.TYPE_CHECKING:
    from .typing import AnyEntityDict, StreamType

REMOVED_VALUE = object()
NOT_SET = object()
SLUGIFY_WHITELIST = string.ascii_letters + string.digits + ".-"
SLUGIFY_SEP_WHITELIST = " ,/\\;:!|*^#@~+_="
PROJECT_NAME_SLUGIFY_WHITELIST = string.ascii_letters + string.digits
PROJECT_NAME_SLUGIFY_SEP_WHITELIST = SLUGIFY_SEP_WHITELIST + ".-"
SLUGIFY_STRIP_CHARS = ".-"

_PLATFORM_NAMES = ("windows", "linux", "darwin")
_ARCH_NAMES = ("x86_64", "arm64")
_ARCH_ALIASES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "x64": "x86_64",
    "arm64": "arm64",
    "aarch64": "arm64",
}
_DISTRO_REGEX = re.compile(r"^[a-z0-9]+$")
_OS_RELEASE_PATHS = ("/etc/os-release", "/usr/lib/os-release")

PatternType = type(re.compile(""))

RepresentationParents = collections.namedtuple(
    "RepresentationParents",
    ("version", "product", "folder", "project")
)

RepresentationHierarchy = collections.namedtuple(
    "RepresentationHierarchy",
    (
        "project",
        "folder",
        "task",
        "product",
        "version",
        "representation",
    )
)

@dataclass
class _TimeoutWrapInfo:
    func = None
    args_pos = 2


def _timeout_kwarg_deprecation(arg):
    """Decorator to add timeout kwarg to function."""
    # TODO remove this deprecation
    wrap_info = _TimeoutWrapInfo()

    def wrapper(*args, **kwargs):
        if len(args) > wrap_info.args_pos:
            warnings.warn(
                "Timeout was passed as a positional argument please"
                " use timeout=... keyword argument instead. This will stop"
                " working in future versions on ayon-api.",
                category=FutureWarning,
                stacklevel=2,
            )
        return wrap_info.func(*args, **kwargs)

    if not isinstance(arg, int):
        wrap_info.func = arg
        return functools.wraps(arg)(wrapper)

    wrap_info.args_pos = arg
    def main_wrapper(func):
        wrap_info.func = func
        return functools.wraps(func)(wrapper)
    return main_wrapper


class SortOrder(IntEnum):
    """Sort order for GraphQl requests."""
    ascending = 0
    descending = 1

    @classmethod
    def parse_value(cls, value, default=None):
        if value in (cls.ascending, "ascending", "asc"):
            return cls.ascending
        if value in (cls.descending, "descending", "desc"):
            return cls.descending
        return default


class RequestType:
    def __init__(self, name: str):
        self.name: str = name

    def __hash__(self):
        return self.name.__hash__()


class RequestTypes:
    get = RequestType("GET")
    post = RequestType("POST")
    put = RequestType("PUT")
    patch = RequestType("PATCH")
    delete = RequestType("DELETE")


def _get_description(response):
    if HTTPStatus is None:
        return str(response.orig_response)
    return HTTPStatus(response.status).description


class RestApiResponse:
    """API Response."""
    log = logging.getLogger("RestApiResponse")

    def __init__(self, response, data=None):
        if response is None:
            status_code = 500
        else:
            status_code = response.status_code
        self._response = response
        self.status = status_code
        self._data = data

    @property
    def text(self):
        if self._response is None:
            return self.detail
        return self._response.text

    @property
    def orig_response(self):
        return self._response

    @property
    def headers(self):
        if self._response is None:
            return {}
        return self._response.headers

    @property
    def data(self):
        if self._data is None:
            try:
                self._data = self.orig_response.json()
            except (AttributeError, RequestsJSONDecodeError):
                self._data = {}
        return self._data

    @property
    def content(self):
        if self._response is None:
            return b""
        return self._response.content

    @property
    def content_type(self) -> str | None:
        return self.headers.get("Content-Type")

    @property
    def detail(self):
        detail = self.get("detail")
        if detail:
            return detail
        return _get_description(self)

    @property
    def status_code(self) -> int:
        return self.status

    @property
    def ok(self) -> bool:
        if self._response is not None:
            return self._response.ok
        return False

    def raise_for_status(self, message=None):
        if self._response is None:
            if self._data and self._data.get("detail"):
                if self.status_code == 401:
                    raise UnauthorizedError(self._data["detail"])
                raise ServerError(self._data["detail"])
            raise ValueError("Response is not available.")

        try:
            self._response.raise_for_status()
        except requests.exceptions.HTTPError as exc:
            if message is None:
                message = str(exc)

            submsg = ""
            if self.data:
                submsg = json.dumps(self.data, indent=4)

            self.log.warning(
                "HTTP request error: %s%s%s",
                message,
                "\n" if submsg else "",
                submsg,
            )

            detail = self.data.get("detail")
            if detail:
                message = f"{message} ({detail})"
            if self.status_code == 401:
                raise UnauthorizedError(message, exc.response)
            raise HTTPRequestError(message, exc.response)

    def __enter__(self, *args, **kwargs):
        return self._response.__enter__(*args, **kwargs)

    def __contains__(self, key):
        return key in self.data

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.status}]>"

    def __len__(self):
        return int(200 <= self.status < 400)

    def __bool__(self):
        return 200 <= self.status < 400

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        data = self.data
        if isinstance(data, dict):
            return self.data.get(key, default)
        return default


def fill_own_attribs(entity: AnyEntityDict) -> None:
    """Fill own attributes.

    Prepare data with own attributes to 'own_attributes'. Prepare data based on
        a list of attribute names in 'ownAttrib' and 'attrib'. If is not
        attribute in 'ownAttrib' then it's value is set to 'None'.

    'ownAttrib' is replaced with the same data for backwards compatibility.

    This can be used with a project, folder or task entity. All other entities
        don't use hierarchical attributes and 'attrib' values are
        "real values".

    Args:
        entity (dict): Entity dictionary.

    """
    if not entity or not entity.get("attrib"):
        return

    attributes = entity.get("ownAttrib")
    if attributes is None:
        return
    attributes = set(attributes)

    own_attrib = {}
    for key, value in entity["attrib"].items():
        if key not in attributes:
            own_attrib[key] = None
        else:
            own_attrib[key] = copy.deepcopy(value)

    entity["own_attributes"] = own_attrib
    # TODO remove when nothing uses 'ownAttrib' as dictionary,
    #   it should be list of attribute names as returned from server
    entity["ownAttrib"] = copy.deepcopy(own_attrib)


def _convert_filter_value(value: Any) -> list[Any] | None:
    if value is None:
        return None

    if isinstance(value, PatternType):
        return [value.pattern]

    if isinstance(value, (int, float, str, bool)):
        return [value]
    return list(set(value))


def prepare_list_filters(
    output: dict[str, Any], *args: tuple[str, Any], **kwargs: Any
) -> bool:
    for key, value in itertools.chain(args, kwargs.items()):
        value = _convert_filter_value(value)
        if value is None:
            continue
        if not value:
            return False
        output[key] = value
    return True


def get_default_timeout() -> float:
    """Default value for requests timeout.

    First looks for environment variable SERVER_TIMEOUT_ENV_KEY which
    can affect timeout value. If not available then use 10.0 s.

    Returns:
        float: Timeout value in seconds.

    """
    try:
        return float(os.environ.get(SERVER_TIMEOUT_ENV_KEY))
    except (ValueError, TypeError):
        pass
    return 10.0


def get_default_settings_variant() -> str:
    """Default settings variant.

    Returns:
        str: Settings variant from environment variable or 'production'.

    """
    return os.environ.get(DEFAULT_VARIANT_ENV_KEY) or "production"


def get_machine_name() -> str:
    """Get machine name.

    Returns:
        str: Machine name.

    """
    return unidecode.unidecode(platform.node())


def get_default_site_id() -> str | None:
    """Site id used for server connection.

    Returns:
        str | None: Site id from environment variable or None.

    """
    return os.environ.get(SITE_ID_ENV_KEY)


class ThumbnailContent:
    """Wrapper for thumbnail content.

    Args:
        project_name (str): Project name.
        thumbnail_id (str | None): Thumbnail id.
        content (bytes | None): Thumbnail content.
        content_type (str | None): Content type e.g. 'image/png'.

    """
    def __init__(
        self,
        project_name: str,
        thumbnail_id: str | None,
        content: bytes | None,
        content_type: str | None,
    ):
        self.project_name: str = project_name
        self.thumbnail_id: str | None = thumbnail_id
        self.content_type: str | None = content_type
        self.content: bytes = content or b""

    @property
    def id(self) -> str | None:
        """Wrapper for thumbnail id."""
        return self.thumbnail_id

    @property
    def is_valid(self) -> bool:
        """Content of thumbnail is valid.

        Returns:
            bool: Content is valid and can be used.

        """
        return (
            self.thumbnail_id is not None
            and self.content_type is not None
        )


def prepare_query_string(
    key_values: dict[str, Any], skip_none: bool = True
) -> str:
    """Prepare data to query string.

    If there are any values a query starting with '?' is returned otherwise
    an empty string.

    Args:
         key_values (dict[str, Any]): Query values.
         skip_none (bool): Filter values which are 'None'.

    Returns:
        str: Query string.

    """
    if skip_none:
        key_values = {
            key: value
            for key, value in key_values.items()
            if value is not None
        }

    if not key_values:
        return ""
    return f"?{urlencode(key_values)}"


def create_entity_id() -> str:
    return uuid.uuid1().hex


def convert_entity_id(entity_id) -> str | None:
    if not entity_id:
        return None

    if isinstance(entity_id, uuid.UUID):
        return entity_id.hex

    try:
        return uuid.UUID(entity_id).hex

    except (TypeError, ValueError, AttributeError):
        pass
    return None


def convert_or_create_entity_id(entity_id: str | None = None) -> str:
    output = convert_entity_id(entity_id)
    if output is None:
        output = create_entity_id()
    return output


def entity_data_json_default(value: Any) -> Any:
    if isinstance(value, datetime.datetime):
        return int(value.timestamp())

    raise TypeError(
        f"Object of type {type(value)} is not JSON serializable"
    )


def slugify_string(
    input_string: str,
    separator: str = "_",
    slug_whitelist: Iterable[str] = SLUGIFY_WHITELIST,
    split_chars: Iterable[str] = SLUGIFY_SEP_WHITELIST,
    min_length: int = 1,
    lower: bool = False,
    make_set: bool = False,
    strip_chars: str = SLUGIFY_STRIP_CHARS,
) -> str | set[str]:
    """Slugify a text string.

    This function removes transliterates input string to ASCII, removes
    special characters and use join resulting elements using
    specified separator.

    By default the result is a valid AYON entity name (folder, task,
    product...). Dots and dashes are kept inside a name, but not at its
    start or end. Use 'slugify_project_name' for project names.

    Args:
        input_string (str): Input string to slugify
        separator (str): A string used to separate returned elements
            (default: "_")
        slug_whitelist (str): Characters allowed in the output
            (default: ascii letters, digits and the separator)
        split_chars (str): Set of characters used for word splitting
            (there is a sane default)
        lower (bool): Convert to lower-case (default: False)
        make_set (bool): Return "set" object instead of string.
        min_length (int): Minimal length of an element (word).
        strip_chars (str): Characters removed from start and end of each
            element (default: dot and dash).

    Returns:
        str | set[str]: Based on 'make_set' value returns slugified string.

    """
    tmp_string = unidecode.unidecode(input_string)
    if lower:
        tmp_string = tmp_string.lower()

    parts = [
        # Remove all characters that are not in whitelist
        re.sub(
            "[^{}]".format(re.escape(slug_whitelist)), "", part
        ).strip(strip_chars)
        # Split text into part by split characters
        for part in re.split("[{}]".format(re.escape(split_chars)), tmp_string)
    ]
    # Filter text parts by length
    filtered_parts = [
        part
        for part in parts
        if len(part) >= min_length
    ]
    if make_set:
        return set(filtered_parts)
    return separator.join(filtered_parts)


def slugify_project_name(input_string: str) -> str:
    """Slugify a text string to a valid AYON project name.

    Project names allow only ASCII letters, digits and underscores.

    Args:
        input_string (str): Input string to slugify.

    Returns:
        str: Slugified project name.

    """
    return slugify_string(
        input_string,
        slug_whitelist=PROJECT_NAME_SLUGIFY_WHITELIST,
        split_chars=PROJECT_NAME_SLUGIFY_SEP_WHITELIST,
    )


def failed_json_default(value: Any) -> str:
    return f"< Failed value {type(value)} > {value}"


def prepare_attribute_changes(
    old_entity: AnyEntityDict,
    new_entity: AnyEntityDict,
    replace: int = False,
) -> dict[str, Any]:
    attrib_changes = {}
    new_attrib = new_entity.get("attrib")
    old_attrib = old_entity.get("attrib")
    if new_attrib is None:
        if not replace:
            return attrib_changes
        new_attrib = {}

    if old_attrib is None:
        return new_attrib

    for attr, new_attr_value in new_attrib.items():
        old_attr_value = old_attrib.get(attr)
        if old_attr_value != new_attr_value:
            attrib_changes[attr] = new_attr_value

    if replace:
        for attr in old_attrib:
            if attr not in new_attrib:
                attrib_changes[attr] = REMOVED_VALUE

    return attrib_changes


def prepare_entity_changes(
    old_entity: AnyEntityDict,
    new_entity: AnyEntityDict,
    replace: bool = False,
) -> dict[str, Any]:
    """Prepare changes of entities."""
    changes = {}
    for key, new_value in new_entity.items():
        if key == "attrib":
            continue

        old_value = old_entity.get(key)
        if old_value != new_value:
            changes[key] = new_value

    if replace:
        for key in old_entity:
            if key not in new_entity:
                changes[key] = REMOVED_VALUE

    attr_changes = prepare_attribute_changes(old_entity, new_entity, replace)
    if attr_changes:
        changes["attrib"] = attr_changes
    return changes


def get_requests_ca_bundle() -> str | None:
    """CA bundle used by 'requests' for ssl verification.

    Returns:
        str | None: Path to CA bundle file or directory.

    """
    # Same order as 'requests' uses when 'trust_env' is enabled
    for env_key in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        path = os.environ.get(env_key)
        if path:
            return path
    try:
        from requests.certs import where

        return where()
    except Exception:
        return None


def create_ssl_context(ca_path: str) -> ssl.SSLContext:
    """SSL context trusting default CA bundle and CA certificates from path.

    A CA file passed to 'requests' or 'websocket' replaces their default
        CA bundle, so a server signed by a private CA would be trusted but
        nothing else (e.g. redirects to cloud storage). The context trusts
        both instead.

    Args:
        ca_path (str): Path to CA file or directory with CA certificates.

    Returns:
        ssl.SSLContext: SSL context for client connections.

    Raises:
        OSError: CA certificates could not be loaded from the path.

    """
    default_bundle = get_requests_ca_bundle()
    if default_bundle and os.path.isdir(default_bundle):
        context = ssl.create_default_context(capath=default_bundle)
    elif default_bundle:
        context = ssl.create_default_context(cafile=default_bundle)
    else:
        context = ssl.create_default_context()
    # Same as 'urllib3' 2 default context, certificate without
    #   'subjectAltName' is not matched by its 'commonName'
    context.hostname_checks_common_name = False

    try:
        if os.path.isdir(ca_path):
            context.load_verify_locations(capath=ca_path)
        else:
            context.load_verify_locations(cafile=ca_path)
    except OSError as exc:
        # Errors of 'ssl' do not contain the path
        raise OSError(
            f"Could not load CA certificates from '{ca_path}': {exc}"
        ) from exc
    return context


class _CAFileAdapter(requests.adapters.HTTPAdapter):
    """HTTP adapter trusting additional CA certificates.

    Used when 'ssl_verify' is a path. The session still has 'verify' set
        to the path, which 'urllib3' loads to the context too.

    All connections of the adapter share one SSL context, and 'urllib3'
        loads the client certificate and 'verify' path of each request
        into it. Create a new adapter when the client certificate changes
        ('apply_ssl_verify'). Passing 'verify' per request does not
        restrict trust to it, and other path adds CA to the context for
        all following connections.

    Args:
        ca_path (str): Path to CA file or directory with CA certificates.

    """
    def __init__(self, ca_path: str, **kwargs) -> None:
        ssl_context = create_ssl_context(ca_path)
        # 'urllib3' matches hostname on its own, same as with its default
        #   context. Python's check fails for IP addresses on 'urllib3' 1.x,
        #   which does not send server hostname for them.
        ssl_context.check_hostname = False
        self._ssl_context = ssl_context
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs) -> None:
        kwargs["ssl_context"] = self._ssl_context
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        proxy_kwargs["ssl_context"] = self._ssl_context
        return super().proxy_manager_for(proxy, **proxy_kwargs)


def apply_ssl_verify(
    session: requests.Session, ssl_verify: bool | str | None
) -> None:
    """Set 'verify' of session and mount adapter for CA path."""
    session.verify = ssl_verify
    current = getattr(session, "adapters", {}).get("https://")
    if isinstance(ssl_verify, str):
        adapter = _CAFileAdapter(ssl_verify)
    elif isinstance(current, _CAFileAdapter):
        adapter = requests.adapters.HTTPAdapter()
    else:
        return
    session.mount("https://", adapter)
    if current is not None:
        current.close()


def resolve_ssl_args(
    verify: str | bool | None,
    cert: str | None,
) -> tuple[str | bool, str | None]:
    """Resolve SSL verification and client certificate for requests.

    'None' values are filled from environment variables:
    - 'verify' from 'AYON_CA_FILE', 'True' if it is not set.
    - 'cert' from 'AYON_CERT_FILE', no client certificate if it is not set.

    Other values skip the environment variables. That is useful e.g. for
        a process connected to multiple servers, where only some of them
        use the CA file:
    - 'verify=True' uses only the default CA bundle.
    - 'verify=False' disables verification.
    - 'verify="<path>"' trusts the CA file (or directory) in addition to
        the default CA bundle.
    - 'cert=""' does not use any client certificate.
    - 'cert="<path>"' uses the client certificate.

    Empty string 'cert' is kept, so passing the result to other functions
        does not fill it from the environment again.

    Args:
        verify (str | bool | None): SSL verification.
        cert (str | None): Path to client certificate file.

    Returns:
        tuple[str | bool, str | None]: SSL verification and client
            certificate.

    """
    if verify is None:
        verify = os.environ.get("AYON_CA_FILE") or True

    if cert is None:
        cert = os.environ.get("AYON_CERT_FILE") or None
    return verify, cert


def send_request(
    request_type: RequestType,
    url: str,
    verify: str | bool | None = None,
    cert: str | None = None,
    **kwargs,
) -> requests.Response:
    """Send request without existing session.

    Same as 'requests.get' and others, but CA file in 'verify' is trusted
        in addition to default CA bundle, same as in 'ServerAPI'.

    Args:
        request_type (RequestType): Type of request.
        url (str): Request url.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.
        **kwargs: Keyword arguments for 'requests'.

    Returns:
        requests.Response: Response from server.

    """
    verify, cert = resolve_ssl_args(verify, cert)

    session = requests.Session()
    try:
        session.cert = cert
        apply_ssl_verify(session, verify)
        func = getattr(session, request_type.name.lower())
        return func(url, **kwargs)
    finally:
        session.close()


def _try_parse_url(url: str) -> ParseResult | None:
    try:
        return urlparse(url)
    except BaseException:
        return None


def _try_connect_to_server(
    url: str,
    timeout: float | None,
    verify: str | bool | None,
    cert: str | None,
) -> str | None:
    if timeout is None:
        timeout = get_default_timeout()

    try:
        # TODO add validation if the url lead to AYON server
        #   - this won't validate if the url lead to 'google.com'
        response = send_request(
            RequestTypes.get,
            f"{url}/api/info",
            timeout=timeout,
            verify=verify,
            cert=cert,
        )
        _ = response.json()
        if response.history:
            return response.history[-1].headers["location"].rstrip("/")
        return url

    except Exception:
        print(f"Failed to connect to '{url}'")
        traceback.print_exc()

    return None


@_timeout_kwarg_deprecation(3)
def login_to_server(
    url: str,
    username: str,
    password: str,
    timeout: float | None = None,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> str | None:
    """Use login to the server to receive token.

    Args:
        url (str): Server url.
        username (str): User's username.
        password (str): User's password.
        timeout (float | None): Timeout for request. Value from
            'get_default_timeout' is used if not specified.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.

    Returns:
        str | None: User's token if login was successfull.
            Otherwise 'None'.

    """
    if timeout is None:
        timeout = get_default_timeout()

    headers = {"Content-Type": "application/json"}
    response = send_request(
        RequestTypes.post,
        f"{url}/api/auth/login",
        headers=headers,
        json={
            "name": username,
            "password": password
        },
        timeout=timeout,
        verify=verify,
        cert=cert,
    )
    token = None
    # 200 - success
    # 401 - invalid credentials
    # *   - other issues
    if response.status_code == 200:
        token = response.json()["token"]
    return token


@_timeout_kwarg_deprecation
def logout_from_server(
    url: str,
    token: str,
    timeout: float | None = None,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> None:
    """Logout from server and throw token away.

    Args:
        url (str): Url from which should be logged out.
        token (str): Token which should be used to log out.
        timeout (float | None): Timeout for request. Value from
            'get_default_timeout' is used if not specified.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.

    """
    if timeout is None:
        timeout = get_default_timeout()

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    send_request(
        RequestTypes.post,
        f"{url}/api/auth/logout",
        headers=headers,
        timeout=timeout,
        verify=verify,
        cert=cert,
    )


@dataclass
class UserInfo:
    """User information."""
    is_valid: bool = False
    is_service: bool = False
    username: str | None = None
    response: requests.Response | None = None


def get_user_info_by_token(
    url: str,
    token: str,
    *,
    verify: str | bool | None = None,
    cert: str | None = None,
    timeout: float | None = None,
    session: requests.Session | None = None,
) -> UserInfo:
    """Get user information by url and token.

    Args:
        url (str): Server url.
        token (str): User's token.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.
        timeout (float | None): Timeout for request. Value from
            'get_default_timeout' is used if not specified.
        session (requests.Session | None): Session used for requests, so
            its connection can be reused. New connection is used for each
            request if not specified.

    Returns:
        UserInfo: User information if url and token are valid.

    """
    output = UserInfo()
    if not token:
        return output

    if timeout is None:
        timeout = get_default_timeout()

    verify, cert = resolve_ssl_args(verify, cert)

    base_headers = {
        "Content-Type": "application/json",
    }
    # Session tokens created by AYON are 64 characters long, so try
    #   'Authorization' header first for those and 'X-Api-Key' first for
    #   anything else. Valid tokens are then checked with a single request.
    auth_headers = [({"X-Api-Key": token}, True)]
    user_item = ({"Authorization": f"Bearer {token}"}, False)
    if len(token) == 64:
        auth_headers.insert(0, user_item)
    else:
        auth_headers.append(user_item)

    if session is None:
        request_func = functools.partial(send_request, RequestTypes.get)
    else:
        request_func = session.get
    for header_value, is_service in auth_headers:
        headers = base_headers.copy()
        headers.update(header_value)
        response = request_func(
            f"{url}/api/users/me",
            headers=headers,
            timeout=timeout,
            verify=verify,
            cert=cert,
        )

        output = UserInfo(
            is_valid=response.status_code == 200,
            is_service=is_service,
            response=response,
        )
        if output.is_valid:
            output.username = response.json().get("name")
            break
    return output


@_timeout_kwarg_deprecation
def get_user_by_token(
    url: str,
    token: str,
    timeout: float | None = None,
    *,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> dict[str, Any] | None:
    """Get user information by url and token.

    Args:
        url (str): Server url.
        token (str): User's token.
        timeout (float | None): Timeout for request. Value from
            'get_default_timeout' is used if not specified.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.

    Returns:
        dict[str, Any] | None: User information if url and token are valid.

    """
    user_info = get_user_info_by_token(
        url, token, timeout=timeout, verify=verify, cert=cert,
    )
    if user_info.is_valid:
        return user_info.response.json()
    return None


@_timeout_kwarg_deprecation
def is_token_valid(
    url: str,
    token: str,
    timeout: float | None = None,
    *,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> bool:
    """Check if token is valid.

    Token can be a user token or service api key.

    Args:
        url (str): Server url.
        token (str): User's token.
        timeout (float | None): Timeout for request. Value from
            'get_default_timeout' is used if not specified.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.

    Returns:
        bool: True if token is valid.

    """
    user_info = get_user_info_by_token(
        url, token, timeout=timeout, verify=verify, cert=cert
    )
    return user_info.is_valid


@_timeout_kwarg_deprecation(1)
def validate_url(
    url: str,
    timeout: int | None = None,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> str:
    """Validate url if is valid and server is available.

    Validation checks if can be parsed as url and contains scheme.

    Function will try to autofix url thus will return modified url when
    connection to server works.

    .. highlight:: python
    .. code-block:: python

        my_url = "my.server.url"
        try:
            # Store new url
            validated_url = validate_url(my_url)

        except UrlError:
            # Handle invalid url
            ...

    Args:
        url (str): Server url.
        timeout (int | None): Timeout in seconds for connection to server.

    Returns:
        Url which was used to connect to server.

    Raises:
        UrlError: Error with short description and hints for user.

    """
    stripped_url = url.strip()
    if not stripped_url:
        raise UrlError(
            "Invalid url format. Url is empty.",
            title="Invalid url format",
            hints=["url seems to be empty"]
        )

    # Not sure if this is good idea?
    modified_url = stripped_url.rstrip("/")

    # Make sure url has http scheme
    if not modified_url.lower().startswith("http"):
        modified_url = f"http://{modified_url}"

    parsed_url = _try_parse_url(modified_url)
    universal_hints = [
        "does the url work in browser?"
    ]
    if parsed_url is None:
        raise UrlError(
            (
                "Invalid url format. Url cannot be parsed"
                f" as url \"{modified_url}\"."
            ),
            title="Invalid url format",
            hints=universal_hints
        )

    pathless_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
    if parsed_url.path:
        new_url = _try_connect_to_server(
            pathless_url,
            timeout=timeout,
            verify=verify,
            cert=cert,
        )
        if new_url:
            return new_url

    new_url = _try_connect_to_server(
        modified_url,
        timeout=timeout,
        verify=verify,
        cert=cert,
    )
    if new_url:
        return new_url

    hints = []
    if parsed_url.path:
        hints.append(f"did you mean \"{pathless_url}\"?")

    raise UrlNotReached(
        f"Couldn't connect to server on \"{url}\"",
        title="Couldn't connect to server",
        hints=hints + universal_hints
    )


class TransferProgress:
    """Object to store progress of download/upload from/to server."""

    def __init__(self):
        self._attempt: int = 0
        self._started: bool = False
        self._transfer_done: bool = False
        self._transferred: int = 0
        self._content_size: int | None = None

        self._failed: bool = False
        self._fail_reason: str | None = None

        self._source_url: str = "N/A"
        self._destination_url: str = "N/A"

    def get_content_size(self) -> int | None:
        """Content size in bytes.

        Returns:
            int | None: Content size in bytes or None
                if is unknown.

        """
        return self._content_size

    def set_content_size(self, content_size: int | str) -> None:
        """Set content size in bytes.

        Args:
            content_size (int): Content size in bytes.

        Raises:
            ValueError: If content size was already set.

        """
        if self._content_size is not None:
            raise ValueError("Content size was set more then once")
        self._content_size = int(content_size)

    def get_started(self) -> bool:
        """Transfer was started.

        Returns:
            bool: True if transfer started.

        """
        return self._started

    def set_started(self) -> None:
        """Mark that transfer started.

        Raises:
            ValueError: If transfer was already started.

        """
        if self._started:
            raise ValueError("Progress already started")
        self._started = True
        self._attempt = 1

    def get_attempt(self) -> int:
        """Find out which attempt of progress it is."""
        return self._attempt

    def next_attempt(self) -> None:
        """Start new attempt of progress."""
        if not self._started:
            raise ValueError("Progress did not start yet")
        self._attempt += 1

    def get_transfer_done(self) -> bool:
        """Transfer finished.

        Returns:
            bool: Transfer finished.

        """
        return self._transfer_done

    def set_transfer_done(self) -> None:
        """Mark progress as transfer finished.

        Raises:
            ValueError: If progress was already marked as done
                or wasn't started yet.

        """
        if self._transfer_done:
            raise ValueError("Progress was already marked as done")
        if not self._started:
            raise ValueError("Progress didn't start yet")
        self._transfer_done = True

    def get_failed(self) -> bool:
        """Transfer failed.

        Returns:
            bool: True if transfer failed.

        """
        return self._failed

    def get_fail_reason(self) -> str | None:
        """Get reason why transfer failed.

        Returns:
            str | None: Reason why transfer
                failed or None.

        """
        return self._fail_reason

    def set_failed(self, reason: str) -> None:
        """Mark progress as failed.

        Args:
            reason (str): Reason why transfer failed.

        """
        self._fail_reason = reason
        self._failed = True

    def get_transferred_size(self) -> int:
        """Already transferred size in bytes.

        Returns:
            int: Already transferred size in bytes.

        """
        return self._transferred

    def set_transferred_size(self, transferred: int) -> None:
        """Set already transferred size in bytes.

        Args:
            transferred (int): Already transferred size in bytes.

        """
        self._transferred = transferred

    def reset_transferred(self) -> None:
        """Reset transferred size to initial value."""
        self._transferred = 0

    def add_transferred_chunk(self, chunk_size: int) -> None:
        """Add transferred chunk size in bytes.

        Args:
            chunk_size (int): Add transferred chunk size
                in bytes.

        """
        self._transferred += chunk_size

    def get_source_url(self) -> str:
        """Source url from where transfer happens.

        Note:
            Consider this as title. Must be set using
                'set_source_url' or 'N/A' will be returned.

        Returns:
            str: Source url from where transfer happens.

        """
        return self._source_url

    def set_source_url(self, url: str) -> None:
        """Set source url from where transfer happens.

        Args:
            url (str): Source url from where transfer happens.

        """
        self._source_url = url

    def get_destination_url(self) -> str:
        """Destination url where transfer happens.

        Note:
            Consider this as title. Must be set using
                'set_source_url' or 'N/A' will be returned.

        Returns:
            str: Destination url where transfer happens.

        """
        return self._destination_url

    def set_destination_url(self, url: str) -> None:
        """Set destination url where transfer happens.

        Args:
            url (str): Destination url where transfer happens.

        """
        self._destination_url = url

    @property
    def is_running(self) -> bool:
        """Check if transfer is running.

        Returns:
            bool: True if transfer is running.

        """
        if (
            not self.started
            or self.transfer_done
            or self.failed
        ):
            return False
        return True

    @property
    def transfer_progress(self) -> float | None:
        """Get transfer progress in percents.

        Returns:
            float | None: Transfer progress in percents or 'None'
                if content size is unknown.

        """
        if self._content_size is None:
            return None
        return (self._transferred * 100.0) / float(self._content_size)

    content_size = property(get_content_size, set_content_size)
    started = property(get_started)
    transfer_done = property(get_transfer_done)
    failed = property(get_failed)
    fail_reason = property(get_fail_reason)
    source_url = property(get_source_url, set_source_url)
    destination_url = property(get_destination_url, set_destination_url)
    transferred_size = property(get_transferred_size, set_transferred_size)


def create_dependency_package_basename(
    platform_name: str | None = None
) -> str:
    """Create basename for dependency package file.

    Args:
        platform_name (str | None): Name of platform for which the
            bundle is targeted. Default value is current platform.

    Returns:
        str: Dependency package name with timestamp and platform.

    """
    if platform_name is None:
        platform_name = platform.system().lower()

    now_date = datetime.datetime.now()
    time_stamp = now_date.strftime("%y%m%d%H%M")
    return f"ayon_{time_stamp}_{platform_name}"


def normalize_arch(machine: str | None = None) -> str:
    """Normalize CPU architecture name.

    Known values are converted to 'x86_64' or 'arm64'. Unknown values
        are returned lowercased, but they are not valid architecture values
        for installers or dependency packages.

    Args:
        machine (str | None): Machine name e.g. output of
            'platform.machine()'. Current machine is used if not passed.

    Returns:
        str: Normalized architecture name.

    """
    if machine is None:
        machine = platform.machine()
    machine = machine.strip().lower()
    arch = _ARCH_ALIASES.get(machine)
    if arch is not None:
        return arch
    if machine.startswith("armv8"):
        return "arm64"
    return machine


def sanitize_distro_name(name: str) -> str:
    """Sanitize linux distribution name.

    Value is lowercased and all characters that are not in '[a-z0-9]'
        are removed.

    Args:
        name (str): Distribution name e.g. 'Rocky9' or 'ubuntu-22'.

    Returns:
        str: Sanitized distribution name. Can be empty string.

    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _parse_os_release(content: str) -> str | None:
    """Get distribution name from content of 'os-release' file.

    Distribution name is built from 'ID' and major version of 'VERSION_ID'
        e.g. 'rocky9', 'ubuntu22'. Only 'ID' is used if 'VERSION_ID'
        is not available (rolling distributions).

    Args:
        content (str): Content of 'os-release' file.

    Returns:
        str | None: Distribution name or 'None' if could not be resolved.

    """
    values = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value

    distro_id = sanitize_distro_name(values.get("ID", ""))
    if not distro_id:
        return None
    version_id = values.get("VERSION_ID", "")
    major_version = sanitize_distro_name(version_id.split(".")[0])
    distro = f"{distro_id}{major_version}"
    if distro in _ARCH_NAMES:
        return None
    return distro


def get_current_distro() -> str | None:
    """Get linux distribution name of current machine.

    Distribution name is built from 'ID' and major version of 'VERSION_ID'
        in 'os-release' file e.g. 'rocky9', 'ubuntu22'.

    Returns:
        str | None: Distribution name or 'None' if not on linux or
            could not be resolved.

    """
    if platform.system().lower() != "linux":
        return None

    for path in _OS_RELEASE_PATHS:
        try:
            with open(path, "r", encoding="utf-8") as stream:
                content = stream.read()
        except OSError:
            continue
        return _parse_os_release(content)
    return None


def _prepare_platform_variant(
    platform_name: str | None,
    distro: str | None,
    arch: str | None,
) -> tuple[str, str | None, str | None]:
    if platform_name is None:
        platform_name = platform.system().lower()
    platform_name = platform_name.lower()
    if platform_name not in _PLATFORM_NAMES:
        raise ValueError(f"Unknown platform name '{platform_name}'.")

    # Distribution is relevant only for linux
    if platform_name != "linux":
        distro = None

    if distro is not None:
        distro = sanitize_distro_name(distro) or None
        if distro in _ARCH_NAMES:
            raise ValueError(f"Invalid distribution name '{distro}'.")

    if arch is not None:
        arch = normalize_arch(arch) or None
        if arch is not None and arch not in _ARCH_NAMES:
            raise ValueError(f"Unknown architecture '{arch}'.")
    return platform_name, distro, arch


def get_platform_tag(
    platform_name: str | None = None,
    distro: str | None = None,
    arch: str | None = None,
) -> str:
    """Create platform tag.

    Platform tag has format '{platform}[-{distro}][-{arch}]' e.g.
        'windows', 'darwin-arm64', 'linux-rocky9-x86_64'. Platform tags are
        used as keys of dependency packages in bundles.

    Distribution is used only for linux, it is ignored for other platforms.

    Args:
        platform_name (str | None): Platform name ('windows', 'linux'
            or 'darwin'). Current platform is used if not passed.
        distro (str | None): Linux distribution e.g. 'rocky9'. Use
            'get_current_distro' to get distribution of current machine.
        arch (str | None): CPU architecture e.g. 'x86_64' or 'arm64'. Use
            'normalize_arch' to get architecture of current machine.

    Returns:
        str: Platform tag.

    Raises:
        ValueError: When platform name, distro or architecture is not valid.

    """
    platform_name, distro, arch = _prepare_platform_variant(
        platform_name, distro, arch
    )
    return "-".join(
        part
        for part in (platform_name, distro, arch)
        if part
    )


def parse_platform_tag(tag: str) -> tuple[str, str | None, str | None]:
    """Parse platform tag to platform name, distribution and architecture.

    Args:
        tag (str): Platform tag e.g. 'linux-rocky9-x86_64'.

    Returns:
        tuple[str, str | None, str | None]: Platform name, distribution
            and architecture.

    Raises:
        ValueError: When tag is not a valid platform tag.

    """
    parts = tag.split("-")
    platform_name = parts.pop(0)
    if platform_name not in _PLATFORM_NAMES:
        raise ValueError(f"Invalid platform tag '{tag}'.")

    arch = None
    if parts and parts[-1] in _ARCH_NAMES:
        arch = parts.pop(-1)

    distro = None
    if parts:
        distro = parts.pop(0)

    if parts or (
        distro is not None
        and (
            platform_name != "linux"
            or distro in _ARCH_NAMES
            or not _DISTRO_REGEX.match(distro)
        )
    ):
        raise ValueError(f"Invalid platform tag '{tag}'.")
    return platform_name, distro, arch


def get_platform_tag_fallbacks(
    platform_name: str | None = None,
    distro: str | None = None,
    arch: str | None = None,
) -> list[str]:
    """Get platform tags to look for, ordered from most specific.

    Order is '{platform}-{distro}-{arch}', '{platform}-{distro}',
        '{platform}-{arch}' and '{platform}'. Tags that would need missing
        distro or arch are skipped. Can be used to find dependency package
        for a machine in bundle, first tag with a value wins.

    Different distribution or architecture is never used as fallback.

    Args:
        platform_name (str | None): Platform name ('windows', 'linux'
            or 'darwin'). Current platform is used if not passed.
        distro (str | None): Linux distribution e.g. 'rocky9'.
        arch (str | None): CPU architecture e.g. 'x86_64' or 'arm64'.

    Returns:
        list[str]: Platform tags ordered from most specific to generic.

    Raises:
        ValueError: When platform name, distro or architecture is not valid.

    """
    platform_name, distro, arch = _prepare_platform_variant(
        platform_name, distro, arch
    )
    output = []
    for parts in (
        (platform_name, distro, arch),
        (platform_name, distro),
        (platform_name, arch),
        (platform_name,),
    ):
        tag = "-".join(part for part in parts if part)
        if tag not in output:
            output.append(tag)
    return output



def _get_media_mime_type_from_ftyp(content: bytes) -> str | None:
    if content[8:10] == b"qt" or content[8:12] == b"MSNV":
        return "video/quicktime"

    if content[8:12] in (b"3g2a", b"3g2b", b"3g2c", b"KDDI"):
        return "video/3gpp2"

    if content[8:12] in (
        b"isom", b"iso2", b"avc1", b"F4V", b"F4P", b"F4A", b"F4B", b"mmp4",
        # These might be "video/mp4v"
        b"mp41", b"mp42",
        # Nero
        b"NDSC", b"NDSH", b"NDSM", b"NDSP", b"NDSS", b"NDXC", b"NDXH",
        b"NDXM", b"NDXP", b"NDXS",
    ):
        return "video/mp4"

    if content[8:12] in (
        b"3ge6", b"3ge7", b"3gg6",
        b"3gp1", b"3gp2", b"3gp3", b"3gp4", b"3gp5", b"3gp6", b"3gs7",
    ):
        return "video/3gpp"

    if content[8:11] == b"JP2":
        return "image/jp2"

    if content[8:11] == b"jpm":
        return "image/jpm"

    if content[8:11] == b"jpx":
        return "image/jpx"

    if content[8:12] in (b"M4V\x20", b"M4VH", b"M4VP"):
        return "video/x-m4v"

    if content[8:12] in (b"mj2s", b"mjp2"):
        return "video/mj2"
    return None


def _get_media_mime_type_for_content_base(content: bytes) -> str | None:
    """Determine Mime-Type of a file.

    Use header of the file to determine mime type (needs 12 bytes).
    """
    content_len = len(content)
    # Pre-validation (largest definition check)
    # - hopefully there cannot be media defined in less than 12 bytes
    if content_len < 4:
        return None

    # PDF
    if content[0:4] == b"%PDF":
        return "application/pdf"

    # BMP
    if content[0:2] == b"BM":
        return "image/bmp"

    # Tiff
    if content[0:2] in (b"MM", b"II"):
        return "tiff"

    # PNG
    if content[0:4] == b"\211PNG":
        return "image/png"

    # JPEG
    # - [0:2] is constant b"\xff\xd8"
    #   (ref. https://www.file-recovery.com/jpg-signature-format.htm)
    # - [2:4] Marker identifier b"\xff{?}"
    #   (ref. https://www.disktuna.com/list-of-jpeg-markers/)
    # NOTE: File ends with b"\xff\xd9"
    if content[0:3] == b"\xff\xd8\xff":
        return "image/jpeg"

    # Webp
    if content[0:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"

    # Gif
    if content[0:6] in (b"GIF87a", b"GIF89a"):
        return "gif"

    # Adobe PhotoShop file (8B > Adobe, PS > PhotoShop)
    if content[0:4] == b"8BPS":
        return "image/vnd.adobe.photoshop"

    # Windows ICO > this might be wild guess as multiple files can start
    #   with this header
    if content[0:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"

    if content_len < 8:
        return None

    # FTYP
    if content[4:8] == b"ftyp":
        return _get_media_mime_type_from_ftyp(content)

    return None


def _get_svg_mime_type(content: bytes) -> str | None:
    # SVG
    if b'xmlns="http://www.w3.org/2000/svg"' in content:
        return "image/svg+xml"
    return None


def _get_json_mime_type(content: bytes) -> str | None:
    # json
    try:
        json.loads(content.decode("utf-8"))
        return "application/json"
    except (UnicodeDecodeError, ValueError):
        pass
    return None


def get_media_mime_type_for_content(content: bytes) -> str | None:
    mime_type = _get_media_mime_type_for_content_base(content)
    if mime_type is not None:
        return mime_type
    return _get_svg_mime_type(content) or _get_json_mime_type(content)


def get_media_mime_type_for_stream(stream: StreamType) -> str | None:
    # Read only 12 bytes to determine mime type
    content = stream.read(12)
    mime_type = _get_media_mime_type_for_content_base(content)
    if mime_type is not None:
        return mime_type

    content += stream.read()
    return _get_svg_mime_type(content) or _get_json_mime_type(content)


def get_media_mime_type(filepath: str) -> str | None:
    """Determine Mime-Type of a file.

    Args:
        filepath (str): Path to file.

    Returns:
        str | None: Mime type or None if is unknown mime type.

    """
    if not filepath or not os.path.exists(filepath):
        return None

    with open(filepath, "rb") as stream:
        return get_media_mime_type_for_stream(stream)


def take_web_action_event(
    server_url: str,
    action_token: str,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> dict[str, Any]:
    """Take web action event using action token.

    Action token is generated by AYON server and passed to AYON launcher.

    Args:
        server_url (str): AYON server url.
        action_token (str): Action token.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.

    Returns:
        dict[str, Any]: Web action event.

    """
    response = send_request(
        RequestTypes.get,
        f"{server_url}/api/actions/take/{action_token}",
        verify=verify,
        cert=cert,
    )
    response.raise_for_status()
    return response.json()


def abort_web_action_event(
    server_url: str,
    action_token: str,
    reason: str,
    verify: str | bool | None = None,
    cert: str | None = None,
) -> requests.Response:
    """Abort web action event using action token.

    A web action event could not be processed for some reason.

    Args:
        server_url (str): AYON server url.
        action_token (str): Action token.
        reason (str): Reason why webaction event was aborted.
        verify (str | bool | None): SSL verification for request. Value from
            'AYON_CA_FILE' environment variable is used if not specified.
        cert (str | None): SSL certificate for request. Value from
            'AYON_CERT_FILE' environment variable is used if not specified.

    Returns:
        requests.Response: Response from server.

    """
    response = send_request(
        RequestTypes.post,
        f"{server_url}/api/actions/abort/{action_token}",
        json={"message": reason},
        verify=verify,
        cert=cert,
    )
    response.raise_for_status()
    return response
