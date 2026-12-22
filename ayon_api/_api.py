"""Singleton based server api for direct access.

This implementation will be probably the most used part of package. Gives
option to have singleton connection to Server URL based on environment variable
values. All public functions and classes are imported in '__init__.py' so
they're available directly in top module import.

Function that are just wrappers for ServerAPI object are generated
automatically, and changing them manually can cause issues.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
import socket
import typing
from typing import Optional, Iterable, Generator, Any, ContextManager

import requests

from .constants import (
    SERVER_URL_ENV_KEY,
    SERVER_API_ENV_KEY,
)
from .exceptions import FailedServiceInit, UnauthorizedError
from ._api_helpers.base import _PLACEHOLDER
from .utils import (
    NOT_SET,
    SortOrder,
    TransferProgress,
    ThumbnailContent,
    get_default_settings_variant as _get_default_settings_variant,
    RepresentationParents,
    RepresentationHierarchy,
    RestApiResponse,
)
from .server_api import (
    ServerAPI,
    RequestType,
    GraphQlResponse,
)

if typing.TYPE_CHECKING:
    from typing import Union, Literal

    from websocket import WebSocket

    from .typing import (
        ServerVersion,
        ActivityType,
        ActivityReferenceType,
        EntityListEntityType,
        EntityListItemMode,
        EntityListScope,
        ReviewablesEntityType,
        BackgroundOperationTask,
        LinkDirection,
        CreateLinkData,
        CreateLinkResponseData,
        CreateLinksResponseItem,
        EventFilter,
        EventStatus,
        EnrollEventData,
        AttributeScope,
        AttributeSchemaDataDict,
        AttributesSchemaDict,
        AddonsInfoDict,
        InstallersInfoDict,
        DependencyPackagesDict,
        DevBundleAddonInfoDict,
        BundlesInfoDict,
        AnatomyPresetDict,
        SecretDict,
        ProjectListDict,
        AnyEntityDict,
        ProjectDict,
        FolderDict,
        TaskDict,
        ProductDict,
        VersionDict,
        RepresentationDict,
        WorkfileInfoDict,
        FlatFolderDict,
        ProjectHierarchyDict,
        ProductTypeDict,
        ActionEntityTypes,
        ActionManifestDict,
        ActionTriggerResponse,
        ActionTakeResponse,
        ActionConfigResponse,
        ActionModeType,
        StreamType,
        EntityListAttributeDefinitionDict,
        AdvancedFilterDict,
    )
    from .events import EventHub


class GlobalServerAPI(ServerAPI):
    """Extended server api which also handles storing tokens and url.

    Created object expect to have set environment variables
    'AYON_SERVER_URL'. Also is expecting filled 'AYON_API_KEY'
    but that can be filled afterwards with calling 'login' method.
    """

    def __init__(
        self,
        site_id=None,
        client_version=None,
        default_settings_variant=None,
        ssl_verify=None,
        cert=None,
    ):
        url = self.get_url()
        token = self.get_token()

        super(GlobalServerAPI, self).__init__(
            url,
            token,
            site_id,
            client_version,
            default_settings_variant,
            ssl_verify,
            cert,
            # We want to make sure that server and api key validation
            #   happens all the time in 'GlobalServerAPI'.
            create_session=False,
        )
        self.validate_server_availability()
        self.create_session()

    def login(self, username: str, password: str):
        """Login to the server or change user.

        If user is the same as current user and token is available the
        login is skipped.

        """
        previous_token = self._token_info.token
        super().login(username, password)
        if self.has_valid_token and previous_token != self._token_info.token:
            os.environ[SERVER_API_ENV_KEY] = self._token_info.token

    @staticmethod
    def get_url():
        return os.environ.get(SERVER_URL_ENV_KEY)

    @staticmethod
    def get_token():
        return os.environ.get(SERVER_API_ENV_KEY)

    @staticmethod
    def set_environments(url, token):
        """Change url and token environemnts in currently running process.

        Args:
            url (str): New server url.
            token (str): User's token.

        """
        os.environ[SERVER_URL_ENV_KEY] = url or ""
        os.environ[SERVER_API_ENV_KEY] = token or ""


class GlobalContext:
    """Singleton connection holder.

    Goal is to avoid create connection on import which can be dangerous in
    some cases.

    """
    _connection = None

    @classmethod
    def is_connection_created(cls):
        return cls._connection is not None

    @classmethod
    def change_token(cls, url, token):
        GlobalServerAPI.set_environments(url, token)
        if cls._connection is None:
            return

        if cls._connection.get_base_url() == url:
            cls._connection.set_token(token)
        else:
            cls.close_connection()

    @classmethod
    def close_connection(cls):
        if cls._connection is not None:
            cls._connection.close_session()
        cls._connection = None

    @classmethod
    def create_connection(cls, *args, **kwargs):
        if cls._connection is not None:
            cls.close_connection()
        cls._connection = GlobalServerAPI(*args, **kwargs)
        return cls._connection

    @classmethod
    def get_server_api_connection(cls):
        if cls._connection is None:
            cls.create_connection()
        return cls._connection


class ServiceContext:
    """Helper for services running under server.

    When service is running from server the process receives information about
    connection from environment variables. This class helps to initialize the
    values without knowing environment variables (that may change over time).

    All what must be done is to call 'init_service' function/method. The
    arguments are for cases when the service is running in specific environment
    and their values are e.g. loaded from private file or for testing purposes.

    """
    token = None
    server_url = None
    addon_name = None
    addon_version = None
    service_name = None

    @classmethod
    def init_service(
        cls,
        token=None,
        server_url=None,
        addon_name=None,
        addon_version=None,
        service_name=None,
        connect=True
    ):
        token = token or os.environ.get("AYON_API_KEY")
        server_url = server_url or os.environ.get("AYON_SERVER_URL")
        if not server_url:
            raise FailedServiceInit("URL to server is not set")

        if not token:
            raise FailedServiceInit(
                "Token to server {} is not set".format(server_url)
            )

        addon_name = addon_name or os.environ.get("AYON_ADDON_NAME")
        addon_version = addon_version or os.environ.get("AYON_ADDON_VERSION")
        service_name = service_name or os.environ.get("AYON_SERVICE_NAME")

        cls.token = token
        cls.server_url = server_url
        cls.addon_name = addon_name
        cls.addon_version = addon_version
        cls.service_name = service_name or socket.gethostname()

        # Make sure required environments for GlobalServerAPI are set
        GlobalServerAPI.set_environments(cls.server_url, cls.token)

        if connect:
            print("Connecting to server \"{}\"".format(server_url))
            con = GlobalContext.get_server_api_connection()
            username = con.access_token_username
            if username is None:
                raise UnauthorizedError("User is not authorized.")
            print("Logged in as user \"{}\"".format(username))


def init_service(*args, **kwargs):
    """Initialize current connection from service.

    The service expect specific environment variables. The variables must all
    be set to make the connection work as a service.

    """
    ServiceContext.init_service(*args, **kwargs)


def get_service_addon_name():
    """Name of addon which initialized service connection.

    Service context must be initialized to be able to use this function. Call
    'init_service' on you service start to do so.

    Returns:
        Union[str, None]: Name of addon or None.

    """
    return ServiceContext.addon_name


def get_service_addon_version():
    """Version of addon which initialized service connection.

    Service context must be initialized to be able to use this function. Call
    'init_service' on you service start to do so.

    Returns:
        Union[str, None]: Version of addon or None.

    """
    return ServiceContext.addon_version


def get_service_name():
    """Name of service.

    Service context must be initialized to be able to use this function. Call
    'init_service' on you service start to do so.

    Returns:
        Union[str, None]: Name of service if service was registered.

    """
    return ServiceContext.service_name


def get_service_addon_settings(project_name=None):
    """Addon settings of service which initialized service.

    Service context must be initialized to be able to use this function. Call
    'init_service' on you service start to do so.

    Args:
        project_name (Optional[str]): Project name.

    Returns:
        dict[str, Any]: Addon settings.

    Raises:
        ValueError: When service was not initialized.

    """
    addon_name = get_service_addon_name()
    addon_version = get_service_addon_version()
    if addon_name is None or addon_version is None:
        raise ValueError("Service is not initialized")
    return get_addon_settings(
        addon_name, addon_version, project_name=project_name
    )


def is_connection_created():
    """Is global connection created.

    Returns:
        bool: True if connection was connected.

    """
    return GlobalContext.is_connection_created()


def create_connection(site_id=None, client_version=None):
    """Create global connection.

    Args:
        site_id (str): Machine site id/name.
        client_version (str): Desktop app version.

    Returns:
        GlobalServerAPI: Created connection.

    """
    return GlobalContext.create_connection(site_id, client_version)


def close_connection():
    """Close global connection if is connected."""
    GlobalContext.close_connection()


def change_token(url, token):
    """Change connection token for url.

    This function can be also used to change url.

    Args:
        url (str): Server url.
        token (str): API key token.

    """
    GlobalContext.change_token(url, token)


def set_environments(url, token):
    """Set global environments for global connection.

    Args:
        url (Union[str, None]): Url to server or None to unset environments.
        token (Union[str, None]): API key token to be used for connection.

    """
    GlobalServerAPI.set_environments(url, token)


def get_server_api_connection():
    """Access to global scope object of GlobalServerAPI.

    This access expect to have set environment variables 'AYON_SERVER_URL'
    and 'AYON_API_KEY'.

    Returns:
        GlobalServerAPI: Object of connection to server.

    """
    return GlobalContext.get_server_api_connection()


def get_default_settings_variant():
    """Default variant used for settings.

    Returns:
        Union[str, None]: name of variant or None.

    """
    if not GlobalContext.is_connection_created():
        return _get_default_settings_variant()
    con = get_server_api_connection()
    return con.get_default_settings_variant()


@contextmanager
def as_username(
    username: str | None,
    ignore_service_error: bool = False,
) -> ContextManager[None]:
    """Service API will temporarily work as other user.

    This method can be used only if service API key is logged in.

    Args:
        username (str | None): Username to work as when service.
        ignore_service_error (bool): Ignore error when service
            API key is not used.

    Raises:
        ValueError: When connection is not yet authenticated or api key
            is not service token.

    """
    con = get_server_api_connection()
    with con.as_username(
        username, ignore_service_error=ignore_service_error
    ):
        yield


# ------------------------------------------------
#     This content is generated automatically.
# ------------------------------------------------
def get_base_url() -> str:
    con = get_server_api_connection()
    return con.get_base_url()


def get_rest_url() -> str:
    con = get_server_api_connection()
    return con.get_rest_url()


def get_websocket_url(
    endpoint: str,
) -> str:
    """Prepare websocket url from endpoint."""
    con = get_server_api_connection()
    return con.get_websocket_url(
        endpoint=endpoint,
    )


def get_ssl_verify() -> bool | str | None:
    """Enable ssl verification.

    Returns:
        bool | str | None: Current state of ssl verification.

    """
    con = get_server_api_connection()
    return con.get_ssl_verify()


def set_ssl_verify(
    ssl_verify: bool | str | None,
) -> None:
    """Change ssl verification state.

    Args:
        ssl_verify (bool | str | None): Enabled/disable
            ssl verification, can be a path to file.

    """
    con = get_server_api_connection()
    return con.set_ssl_verify(
        ssl_verify=ssl_verify,
    )


def get_cert() -> str | None:
    """Current cert file used for connection to server.

    Returns:
        str | None: Path to cert file.

    """
    con = get_server_api_connection()
    return con.get_cert()


def set_cert(
    cert: str | None,
) -> None:
    """Change cert file used for connection to server.

    Args:
        cert (str | None): Path to cert file.

    """
    con = get_server_api_connection()
    return con.set_cert(
        cert=cert,
    )


def get_timeout() -> float:
    """Current value for requests timeout.

    Returns:
        float: Timeout value in seconds.

    """
    con = get_server_api_connection()
    return con.get_timeout()


def set_timeout(
    timeout: int | float | None,
) -> None:
    """Change timeout value for requests.

    Args:
        timeout (float | None): Timeout value in seconds.

    """
    con = get_server_api_connection()
    return con.set_timeout(
        timeout=timeout,
    )


def get_max_retries() -> int:
    """Current value for requests max retries.

    Returns:
        int: Max retries value.

    """
    con = get_server_api_connection()
    return con.get_max_retries()


def set_max_retries(
    max_retries: int | None,
) -> None:
    """Change max retries value for requests.

    Args:
        max_retries (int | None): Max retries value.

    """
    con = get_server_api_connection()
    return con.set_max_retries(
        max_retries=max_retries,
    )


def is_service_user() -> bool:
    """Check if connection is using service API key.

    Returns:
        bool: Used api key belongs to service user.

    """
    con = get_server_api_connection()
    return con.is_service_user()


def get_site_id() -> str | None:
    """Site id used for connection.

    Site id tells server from which machine/site is connection created and
    is used for default site overrides when settings are received.

    Returns:
        str | None: Site id value or None if not filled.

    """
    con = get_server_api_connection()
    return con.get_site_id()


def set_site_id(
    site_id: str | None,
) -> None:
    """Change site id of connection.

    Behave as specific site for server. It affects default behavior of
    settings getter methods.

    Args:
        site_id (str | None): Site id value, or 'None' to unset.

    """
    con = get_server_api_connection()
    return con.set_site_id(
        site_id=site_id,
    )


def get_client_version() -> str | None:
    """Version of client used to connect to server.

    Client version is AYON client build desktop application.

    Returns:
        str: Client version string used in connection.

    """
    con = get_server_api_connection()
    return con.get_client_version()


def set_client_version(
    client_version: str | None,
) -> None:
    """Set version of client used to connect to server.

    Client version is AYON client build desktop application.

    Args:
        client_version (str | None): Client version string.

    """
    con = get_server_api_connection()
    return con.set_client_version(
        client_version=client_version,
    )


def set_default_settings_variant(
    variant: str,
) -> None:
    """Change default variant for addon settings.

    Note:
        It is recommended to set only 'production' or 'staging' variants
            as default variant.

    Args:
        variant (str): Settings variant name. It is possible to use
            'production', 'staging' or name of dev bundle.

    """
    con = get_server_api_connection()
    return con.set_default_settings_variant(
        variant=variant,
    )


def get_sender() -> str | None:
    """Sender used to send requests.

    Returns:
        str | None: Sender name or None.

    """
    con = get_server_api_connection()
    return con.get_sender()


def set_sender(
    sender: str | None,
) -> None:
    """Change sender used for requests.

    Args:
        sender (str | None): Sender name or None.

    """
    con = get_server_api_connection()
    return con.set_sender(
        sender=sender,
    )


def get_sender_type() -> str | None:
    """Sender type used to send requests.

    Sender type is supported since AYON server 1.5.5 .

    Returns:
        str | None: Sender type or None.

    """
    con = get_server_api_connection()
    return con.get_sender_type()


def set_sender_type(
    sender_type: str | None,
) -> None:
    """Change sender type used for requests.

    Args:
        sender_type (str | None): Sender type or None.

    """
    con = get_server_api_connection()
    return con.set_sender_type(
        sender_type=sender_type,
    )


def create_websocket(
    endpoint: str,
    *,
    timeout: float | None = None,
    headers: dict[str, Any] | None = None,
    sslopt: dict[str, Any] | None = None,
    **kwargs,
) -> WebSocket:
    """Create a websocket connection to AYON server."""
    con = get_server_api_connection()
    return con.create_websocket(
        endpoint=endpoint,
        timeout=timeout,
        headers=headers,
        sslopt=sslopt,
        **kwargs,
    )


def get_info() -> dict[str, Any]:
    """Get information about current used api key.

    By default, the 'info' contains only 'uptime' and 'version'. With
    logged user info also contains information about user and machines on
    which was logged in.

    Todos:
        Use this method for validation of token instead of 'get_user'.

    Returns:
        dict[str, Any]: Information from server.

    """
    con = get_server_api_connection()
    return con.get_info()


def get_server_version() -> str:
    """Get server version.

    Version should match semantic version (https://semver.org/).

    Returns:
        str: Server version.

    """
    con = get_server_api_connection()
    return con.get_server_version()


def get_server_version_tuple() -> ServerVersion:
    """Get server version as tuple.

    Version should match semantic version (https://semver.org/).

    This function only returns first three numbers of version.

    Returns:
        ServerVersion: Server version.

    """
    con = get_server_api_connection()
    return con.get_server_version_tuple()


def is_product_base_type_supported() -> bool:
    """Product base types are available on server."""
    con = get_server_api_connection()
    return con.is_product_base_type_supported()


def links_graphql_support_data() -> bool:
    """Links data can be received by GraphQl."""
    con = get_server_api_connection()
    return con.links_graphql_support_data()


def get_users(
    project_name: str | None = None,
    usernames: Iterable[str] | None = None,
    emails: Iterable[str] | None = None,
    fields: Iterable[str] | None = None,
    own_attributes: bool = False,
) -> Generator[dict[str, Any], None, None]:
    """Get Users.

    Only administrators and managers can fetch all users. For other users
        it is required to pass in 'project_name' filter.

    Args:
        project_name (str | None): Project name.
        usernames (Iterable[str] | None): Filter by usernames.
        emails (Iterable[str] | None): Filter by emails.
        fields (Iterable[str] | None): Fields to be queried
            for users.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on user, other
            attributes have 'None' value.

    Returns:
        Generator[dict[str, Any], None, None]: Queried users.

    """
    con = get_server_api_connection()
    return con.get_users(
        project_name=project_name,
        usernames=usernames,
        emails=emails,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_user_by_name(
    username: str,
    project_name: str | None = None,
    fields: Iterable[str] | None = None,
    own_attributes: bool = False,
) -> dict[str, Any] | None:
    """Get user by name using GraphQl.

    Only administrators and managers can fetch all users. For other users
        it is required to pass in 'project_name' filter.

    Args:
        username (str): Username.
        project_name (str | None): Define scope of project.
        fields (Iterable[str] | None): Fields to be queried for users.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on user, other
            attributes have 'None' value.

    Returns:
        dict[str, Any] | None: User info or None if user is not found.

    """
    con = get_server_api_connection()
    return con.get_user_by_name(
        username=username,
        project_name=project_name,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_user(
    username: str | None = None,
    own_attributes: bool = False,
    fill_attrib: bool = True,
) -> dict[str, Any] | None:
    """Get user info using REST endpoint.

    User contains only explicitly set attributes in 'attrib'.

    Args:
        username (str | None): Username.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on user, other
            attributes have 'None' value.
        fill_attrib (bool): Fill missing attributes in 'attrib' with their
            default values. Requires an additional request for user
            attributes. Use 'False' when attributes are not needed.

    Returns:
        dict[str, Any] | None: User info or None if user is not
            found.

    """
    con = get_server_api_connection()
    return con.get_user(
        username=username,
        own_attributes=own_attributes,
        fill_attrib=fill_attrib,
    )


def get_event_hub() -> EventHub:
    """Get event hub for connection.

    Event hub is used to subscribe to events from server. The hub is
        created on first call, websocket connection is created when
        a callback is registered or when the hub is started.

    Notes:
        Running hub keeps reference to the connection, call
            'EventHub.stop' when the connection is not used anymore.

    Returns:
        EventHub: Event hub instance.

    """
    con = get_server_api_connection()
    return con.get_event_hub()


def raw_post(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.raw_post(
        entrypoint=entrypoint,
        **kwargs,
    )


def raw_put(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.raw_put(
        entrypoint=entrypoint,
        **kwargs,
    )


def raw_patch(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.raw_patch(
        entrypoint=entrypoint,
        **kwargs,
    )


def raw_get(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.raw_get(
        entrypoint=entrypoint,
        **kwargs,
    )


def raw_delete(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.raw_delete(
        entrypoint=entrypoint,
        **kwargs,
    )


def post(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.post(
        entrypoint=entrypoint,
        **kwargs,
    )


def put(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.put(
        entrypoint=entrypoint,
        **kwargs,
    )


def patch(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.patch(
        entrypoint=entrypoint,
        **kwargs,
    )


def get(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.get(
        entrypoint=entrypoint,
        **kwargs,
    )


def delete(
    entrypoint: str,
    **kwargs,
) -> RestApiResponse:
    con = get_server_api_connection()
    return con.delete(
        entrypoint=entrypoint,
        **kwargs,
    )


def get_server_config() -> dict[str, Any]:
    con = get_server_api_connection()
    return con.get_server_config()


def set_server_config(
    studio_name: str | None = None,
    customization: dict[str, Any] | None = None,
    authentication: dict[str, Any] | None = None,
    project_options: dict[str, Any] | None = None,
    changelog: dict[str, Any] | None = None,
) -> None:
    con = get_server_api_connection()
    return con.set_server_config(
        studio_name=studio_name,
        customization=customization,
        authentication=authentication,
        project_options=project_options,
        changelog=changelog,
    )


def get_server_config_overrides() -> dict[str, Any]:
    con = get_server_api_connection()
    return con.get_server_config_overrides()


def get_server_config_value(
    key: str,
) -> Any:
    con = get_server_api_connection()
    return con.get_server_config_value(
        key=key,
    )


def download_server_config_file(
    file_type: Literal["login_background", "studio_logo"],
    filepath: str,
    *,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> TransferProgress:
    """Download server config file.

    Validate if server has config file available first. Method crashes
        if the file is not available.

    Args:
        file_type (Literal["login_background", "studio_logo"]): File to
            download.
        filepath (str): Target filepath.
        chunk_size (int | None): Size of chunks used for download.
        progress (TransferProgress | None): Object to track download
            progress.

    """
    con = get_server_api_connection()
    return con.download_server_config_file(
        file_type=file_type,
        filepath=filepath,
        chunk_size=chunk_size,
        progress=progress,
    )


def download_server_config_file_to_stream(
    file_type: Literal["login_background", "studio_logo"],
    stream: StreamType,
    *,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> TransferProgress:
    """Download server config file to byte stream.

    Validate if server has config file available first. Method crashes
        if the file is not available.

    Args:
        file_type (Literal["login_background", "studio_logo"]): File to
            download.
        stream (StreamType): Stream where downloaded content is stored.
        chunk_size (int | None): Size of chunks used for download.
        progress (TransferProgress | None): Object to track download
            progress.

    """
    con = get_server_api_connection()
    return con.download_server_config_file_to_stream(
        file_type=file_type,
        stream=stream,
        chunk_size=chunk_size,
        progress=progress,
    )


def upload_server_config_file(
    file_type: Literal["login_background", "studio_logo"],
    filepath: str,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> requests.Response:
    """Upload server config file from byte stream.

    TODO create filename using file_type and extension from content_type
        if filename is not specified

    Args:
        file_type (Literal["login_background", "studio_logo"]): File to
            download.
        filepath (str): Filepath used to store the file.
        chunk_size (int | None): Size of chunks used for download.
        progress (TransferProgress | None): Object to track download
            progress.

    Returns:
        requests.Response: Response from upload.

    """
    con = get_server_api_connection()
    return con.upload_server_config_file(
        file_type=file_type,
        filepath=filepath,
        content_type=content_type,
        filename=filename,
        chunk_size=chunk_size,
        progress=progress,
    )


def upload_server_config_file_from_stream(
    file_type: Literal["login_background", "studio_logo"],
    stream: StreamType,
    filename: str,
    *,
    content_type: str | None = None,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> requests.Response:
    """Upload server config file from byte stream.

    TODO create filename using file_type and extension from content_type
        if filename is not specified

    Args:
        file_type (Literal["login_background", "studio_logo"]): File to
            download.
        stream (StreamType): Stream where downloaded content is stored.
        filename (str): Filename used to store the file.
        chunk_size (int | None): Size of chunks used for download.
        progress (TransferProgress | None): Object to track download
            progress.

    Returns:
        requests.Response: Response from upload.

    """
    con = get_server_api_connection()
    return con.upload_server_config_file_from_stream(
        file_type=file_type,
        stream=stream,
        filename=filename,
        content_type=content_type,
        chunk_size=chunk_size,
        progress=progress,
    )


def download_file_to_stream(
    endpoint: str,
    stream: StreamType,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> TransferProgress:
    """Download file from AYON server to IOStream.

    Endpoint can be full url (must start with 'base_url' of api object).

    Progress object can be used to track download. Can be used when
    download happens in thread and other thread want to catch changes over
    time.

    Todos:
        Use retries and timeout.
        Return RestApiResponse.

    Args:
        endpoint (str): Endpoint or URL to file that should be downloaded.
        stream (StreamType): Stream where output will
            be stored.
        chunk_size (int | None): Size of chunks that are received
            in single loop.
        progress (TransferProgress | None): Object that gives ability
            to track download progress.

    """
    con = get_server_api_connection()
    return con.download_file_to_stream(
        endpoint=endpoint,
        stream=stream,
        chunk_size=chunk_size,
        progress=progress,
    )


def download_file(
    endpoint: str,
    filepath: str,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> TransferProgress:
    """Download file from AYON server.

    Endpoint can be full url (must start with 'base_url' of api object).

    Progress object can be used to track download. Can be used when
    download happens in thread and other thread want to catch changes over
    time.

    Todos:
        Use retries and timeout.
        Return RestApiResponse.

    Args:
        endpoint (str): Endpoint or URL to file that should be downloaded.
        filepath (str): Path where file will be downloaded.
        chunk_size (int | None): Size of chunks that are received
            in single loop.
        progress (TransferProgress | None): Object that gives ability
            to track download progress.

    """
    con = get_server_api_connection()
    return con.download_file(
        endpoint=endpoint,
        filepath=filepath,
        chunk_size=chunk_size,
        progress=progress,
    )


def upload_project_file(
    project_name: str,
    filepath: str,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    file_id: str | None = None,
    activity_id: str | None = None,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> requests.Response:
    """Upload project file from a filepath.

    Project files are usually binary files, such as images, videos,
        or other media files that can be accessed via api endpoint
        '{server url}/api/projects/{project_name}/files/{file_id}'.

    Args:
        project_name (str): Project name.
        filepath (str): Path where file will be downloaded.
        content_type (str | None): MIME type of file.
        filename (str | None): Server filename, filename from filepath
            is used if not passed.
        file_id (str | None): File id.
        activity_id (str | None): To which activity is file related.
        chunk_size (int | None): Size of chunks that are received
            in single loop.
        progress (TransferProgress | None): Object that gives ability
            to track download progress.

    Returns:
        requests.Response: Requests response.

    """
    con = get_server_api_connection()
    return con.upload_project_file(
        project_name=project_name,
        filepath=filepath,
        content_type=content_type,
        filename=filename,
        file_id=file_id,
        activity_id=activity_id,
        chunk_size=chunk_size,
        progress=progress,
    )


def upload_project_file_from_stream(
    project_name: str,
    stream: StreamType,
    filename: str,
    *,
    content_type: str | None = None,
    file_id: str | None = None,
    activity_id: str | None = None,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> requests.Response:
    """Upload project file from a filepath.

    Project files are usually binary files, such as images, videos,
        or other media files that can be accessed via api endpoint
        '{server url}/api/projects/{project_name}/files/{file_id}'.

    Args:
        project_name (str): Project name.
        stream (StreamType): Stream used as source for upload.
        filename (str): Name of file on server.
        content_type (str | None): MIME type of file.
        file_id (str | None): File id.
        activity_id (str | None): To which activity is file related.
        chunk_size (int | None): Size of chunks that are received
            in single loop.
        progress (TransferProgress | None): Object that gives ability
            to track download progress.

    Returns:
        requests.Response: Requests response.

    """
    con = get_server_api_connection()
    return con.upload_project_file_from_stream(
        project_name=project_name,
        stream=stream,
        filename=filename,
        content_type=content_type,
        file_id=file_id,
        activity_id=activity_id,
        chunk_size=chunk_size,
        progress=progress,
    )


def download_project_file(
    project_name: str,
    file_id: str,
    filepath: str,
    *,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> TransferProgress:
    """Download project file to filepath.

    Project files are usually binary files, such as images, videos,
        or other media files that can be accessed via api endpoint
        '{server url}/api/projects/{project_name}/files/{file_id}'.

    Args:
        project_name (str): Project name.
        file_id (str): File id.
        filepath (str): Path where file will be downloaded.
        chunk_size (int | None): Size of chunks that are received
            in single loop.
        progress (TransferProgress | None): Object that gives ability
            to track download progress.

    Returns:
        TransferProgress: Progress object.

    """
    con = get_server_api_connection()
    return con.download_project_file(
        project_name=project_name,
        file_id=file_id,
        filepath=filepath,
        chunk_size=chunk_size,
        progress=progress,
    )


def download_project_file_to_stream(
    project_name: str,
    file_id: str,
    stream: StreamType,
    *,
    chunk_size: int | None = None,
    progress: TransferProgress | None = None,
) -> TransferProgress:
    """Download project file to a stream.

    Project files are usually binary files, such as images, videos,
        or other media files that can be accessed via api endpoint
        '{server url}/api/projects/{project_name}/files/{file_id}'.

    Args:
        project_name (str): Project name.
        file_id (str): File id.
        stream (StreamType): Stream where output will be stored.
        chunk_size (int | None): Size of chunks that are received
            in single loop.
        progress (TransferProgress | None): Object that gives ability
            to track download progress.

    Returns:
        TransferProgress: Progress object.

    """
    con = get_server_api_connection()
    return con.download_project_file_to_stream(
        project_name=project_name,
        file_id=file_id,
        stream=stream,
        chunk_size=chunk_size,
        progress=progress,
    )


def delete_project_file(
    project_name: str,
    file_id: str,
) -> None:
    """Delete project file."""
    con = get_server_api_connection()
    return con.delete_project_file(
        project_name=project_name,
        file_id=file_id,
    )


def upload_file_from_stream(
    endpoint: str,
    stream: StreamType,
    progress: TransferProgress | None = None,
    request_type: RequestType | None = None,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    **kwargs,
) -> requests.Response:
    """Upload file to server from bytes.

    Todos:
        Use retries and timeout.
        Return RestApiResponse.

    Args:
        endpoint (str): Endpoint or url where file will be uploaded.
        stream (StreamType): File content stream.
        progress (TransferProgress | None): Object that gives ability
            to track upload progress.
        request_type (RequestType | None): Type of request that will
            be used to upload file.
        content_type (str | None): MIME type of the file.
        filename (str | None): Filename of file on server.
        **kwargs (Any): Additional arguments that will be passed
            to request function.

    Returns:
        requests.Response: Response object

    """
    con = get_server_api_connection()
    return con.upload_file_from_stream(
        endpoint=endpoint,
        stream=stream,
        progress=progress,
        request_type=request_type,
        content_type=content_type,
        filename=filename,
        **kwargs,
    )


def upload_file(
    endpoint: str,
    filepath: str,
    progress: TransferProgress | None = None,
    request_type: RequestType | None = None,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    **kwargs,
) -> requests.Response:
    """Upload file to server.

    Todos:
        Use retries and timeout.
        Return RestApiResponse.

    Args:
        endpoint (str): Endpoint or url where file will be uploaded.
        filepath (str): Source filepath.
        progress (TransferProgress | None): Object that gives ability
            to track upload progress.
        request_type (RequestType | None): Type of request that will
            be used to upload file.
        content_type (str | None): MIME type of the file.
        filename (str | None): Filename of file on server.
        **kwargs (Any): Additional arguments that will be passed
            to request function.

    Returns:
        requests.Response: Response object

    """
    con = get_server_api_connection()
    return con.upload_file(
        endpoint=endpoint,
        filepath=filepath,
        progress=progress,
        request_type=request_type,
        content_type=content_type,
        filename=filename,
        **kwargs,
    )


def upload_reviewable(
    project_name: str,
    version_id: str,
    filepath: str,
    label: str | None = None,
    content_type: str | None = None,
    filename: str | None = None,
    progress: TransferProgress | None = None,
    **kwargs,
) -> requests.Response:
    """Upload reviewable file to server.

    Args:
        project_name (str): Project name.
        version_id (str): Version id.
        filepath (str): Reviewable file path to upload.
        label (str | None): Reviewable label. Filled automatically
            server side with filename.
        content_type (str | None): MIME type of the file.
        filename (str | None): User as original filename. Filename from
            'filepath' is used when not filled.
        progress (TransferProgress | None): Progress.

    Returns:
        requests.Response: Server response.

    """
    con = get_server_api_connection()
    return con.upload_reviewable(
        project_name=project_name,
        version_id=version_id,
        filepath=filepath,
        label=label,
        content_type=content_type,
        filename=filename,
        progress=progress,
        **kwargs,
    )


def trigger_server_restart() -> None:
    """Trigger server restart.

    Restart may be required when a change of specific value happened on
    server.

    """
    con = get_server_api_connection()
    return con.trigger_server_restart()


def query_graphql(
    query: str,
    variables: dict[str, Any] | None = None,
) -> GraphQlResponse:
    """Execute GraphQl query.

    Args:
        query (str): GraphQl query string.
        variables (dict[str, Any] | None): Variables that can be
            used in query.

    Returns:
        GraphQlResponse: Response from server.

    """
    con = get_server_api_connection()
    return con.query_graphql(
        query=query,
        variables=variables,
    )


def get_graphql_schema() -> dict[str, Any]:
    con = get_server_api_connection()
    return con.get_graphql_schema()


def get_server_schema() -> dict[str, Any] | None:
    """Get server schema with info, url paths, components etc.

    Todos:
        Cache schema - How to find out it is outdated?

    Returns:
        dict[str, Any]: Full server schema.

    """
    con = get_server_api_connection()
    return con.get_server_schema()


def get_schemas() -> dict[str, Any]:
    """Get components schema.

    Name of components does not match entity type names e.g. 'project' is
    under 'ProjectModel'. We should find out some mapping. Also, there
    are properties which don't have information about reference to object
    e.g. 'config' has just object definition without reference schema.

    Returns:
        dict[str, Any]: Component schemas.

    """
    con = get_server_api_connection()
    return con.get_schemas()


def get_default_fields_for_type(
    entity_type: str,
) -> set[str]:
    """Default fields for entity type.

    Returns most of commonly used fields from server.

    Args:
        entity_type (str): Name of entity type.

    Returns:
        set[str]: Fields that should be queried from server.

    """
    con = get_server_api_connection()
    return con.get_default_fields_for_type(
        entity_type=entity_type,
    )


def get_rest_entity_by_id(
    project_name: str,
    entity_type: str,
    entity_id: str,
) -> AnyEntityDict | None:
    """Get entity using REST on a project by its id.

    Args:
        project_name (str): Name of project where entity is.
        entity_type (Literal["folder", "task", "product", "version"]): The
            entity type which should be received.
        entity_id (str): Id of entity.

    Returns:
        AnyEntityDict | None: Received entity data.

    """
    con = get_server_api_connection()
    return con.get_rest_entity_by_id(
        project_name=project_name,
        entity_type=entity_type,
        entity_id=entity_id,
    )


def send_batch_operations(
    project_name: str,
    operations: list[dict[str, Any]],
    *,
    can_fail: bool = False,
    wait_for_events: bool = False,
    raise_on_fail: bool = True,
) -> list[dict[str, Any]]:
    """Post multiple CRUD operations to server.

    When multiple changes should be made on server side this is the best
    way to go. It is possible to pass multiple operations to process on a
    server side and do the changes in a transaction.

    Args:
        project_name (str): On which project should be operations
            processed.
        operations (list[dict[str, Any]]): Operations to be processed.
        can_fail (bool): Server will try to process all
            operations even if one of them fails.
        wait_for_events (bool): Wait for events to be processed on server.
        raise_on_fail (bool): Raise exception if an operation
            fails. You can handle failed operations on your own
            when set to 'False'.

    Raises:
        ValueError: Operations can't be converted to json string.
        FailedOperations: When output does not contain server operations
            or 'raise_on_fail' is enabled and any operation fails.

    Returns:
        list[dict[str, Any]]: Operations result with process details.

    """
    con = get_server_api_connection()
    return con.send_batch_operations(
        project_name=project_name,
        operations=operations,
        can_fail=can_fail,
        wait_for_events=wait_for_events,
        raise_on_fail=raise_on_fail,
    )


def send_background_batch_operations(
    project_name: str,
    operations: list[dict[str, Any]],
    *,
    can_fail: bool = False,
    wait_for_events: bool = False,
    raise_on_fail: bool = True,
    wait: bool = False,
) -> BackgroundOperationTask:
    """Post multiple CRUD operations to server.

    When multiple changes should be made on server side this is the best
    way to go. It is possible to pass multiple operations to process on a
    server side and do the changes in a transaction.

    Compared to 'send_batch_operations' this function creates a task on
        server which then can be periodically checked for a status and
        receive it's result.

    When used with 'wait' set to 'True' this method blocks until task is
        finished. Which makes it work as 'send_batch_operations'
        but safer for large operations batch as is not bound to
        response timeout.

    Args:
        project_name (str): On which project should be operations
            processed.
        operations (list[dict[str, Any]]): Operations to be processed.
        can_fail (bool): Server will try to process all
            operations even if one of them fails.
        wait_for_events (bool): Wait for events to be processed on server.
        raise_on_fail (bool): Raise exception if an operation
            fails. You can handle failed operations on your own
            when set to 'False'. Used when 'wait' is enabled.
        wait (bool): Wait for operations to end.

    Raises:
        ValueError: Operations can't be converted to json string.
        FailedOperations: When output does not contain server operations
            or 'raise_on_fail' is enabled and any operation fails.

    Returns:
        BackgroundOperationTask: Background operation.

    """
    con = get_server_api_connection()
    return con.send_background_batch_operations(
        project_name=project_name,
        operations=operations,
        can_fail=can_fail,
        wait_for_events=wait_for_events,
        raise_on_fail=raise_on_fail,
        wait=wait,
    )


def get_background_operations_status(
    project_name: str,
    task_id: str,
) -> BackgroundOperationTask:
    """Get status of background operations task.

    Args:
        project_name (str): Project name.
        task_id (str): Backgorund operation task id.

    Returns:
        BackgroundOperationTask: Background operation.

    """
    con = get_server_api_connection()
    return con.get_background_operations_status(
        project_name=project_name,
        task_id=task_id,
    )


def get_installers(
    version: Optional[str] = None,
    platform_name: Optional[str] = None,
    arch: Optional[str] = None,
    distro_short: Optional[str] = None,
) -> InstallersInfoDict:
    """Information about desktop application installers on server.

    Desktop application installers are helpers to download/update AYON
    desktop application for artists.

    Args:
        version (Optional[str]): Filter installers by version.
        platform_name (Optional[str]): Filter installers by platform name.
        arch (Optional[str]): Filter installers by CPU architecture
            e.g. 'x86_64' or 'arm64'. Ignored by servers that do not
            support platform variants.
        distro_short (Optional[str]): Filter installers by linux
            distribution e.g. 'rocky9' or 'ubuntu22'. Ignored by servers
            that do not support platform variants.

    Returns:
        InstallersInfoDict: Information about installers known for server.

    """
    con = get_server_api_connection()
    return con.get_installers(
        version=version,
        platform_name=platform_name,
        arch=arch,
        distro_short=distro_short,
    )


def create_installer(
    filename: str,
    version: str,
    python_version: str,
    platform_name: str,
    python_modules: dict[str, str],
    runtime_python_modules: dict[str, str],
    checksum: str,
    checksum_algorithm: str,
    file_size: int,
    sources: Optional[list[dict[str, Any]]] = None,
    arch: Optional[str] = None,
    distro_short: Optional[str] = None,
) -> None:
    """Create new installer information on server.

    This step will create only metadata. Make sure to upload installer
        to the server using 'upload_installer' method.

    Runtime python modules are modules that are required to run AYON
        desktop application, but are not added to PYTHONPATH for any
        subprocess.

    Args:
        filename (str): Installer filename.
        version (str): Version of installer.
        python_version (str): Version of Python.
        platform_name (str): Name of platform.
        python_modules (dict[str, str]): Python modules that are available
            in installer.
        runtime_python_modules (dict[str, str]): Runtime python modules
            that are available in installer.
        checksum (str): Installer file checksum.
        checksum_algorithm (str): Type of checksum used to create checksum.
        file_size (int): File size.
        sources (Optional[list[dict[str, Any]]]): List of sources that
            can be used to download file.
        arch (Optional[str]): CPU architecture of the installer
            ('x86_64' or 'arm64'). Use 'None' for generic installer.
        distro_short (Optional[str]): Linux distribution of the
            installer e.g. 'rocky9' or 'ubuntu22'. Only for linux
            installers, use 'None' for generic installer.

    """
    con = get_server_api_connection()
    return con.create_installer(
        filename=filename,
        version=version,
        python_version=python_version,
        platform_name=platform_name,
        python_modules=python_modules,
        runtime_python_modules=runtime_python_modules,
        checksum=checksum,
        checksum_algorithm=checksum_algorithm,
        file_size=file_size,
        sources=sources,
        arch=arch,
        distro_short=distro_short,
    )


def update_installer(
    filename: str,
    sources: list[dict[str, Any]],
) -> None:
    """Update installer information on server.

    Args:
        filename (str): Installer filename.
        sources (list[dict[str, Any]]): List of sources that
            can be used to download file. Fully replaces existing sources.

    """
    con = get_server_api_connection()
    return con.update_installer(
        filename=filename,
        sources=sources,
    )


def delete_installer(
    filename: str,
) -> None:
    """Delete installer from server.

    Args:
        filename (str): Installer filename.

    """
    con = get_server_api_connection()
    return con.delete_installer(
        filename=filename,
    )


def download_installer(
    filename: str,
    dst_filepath: str,
    chunk_size: Optional[int] = None,
    progress: Optional[TransferProgress] = None,
) -> TransferProgress:
    """Download installer file from server.

    Args:
        filename (str): Installer filename.
        dst_filepath (str): Destination filepath.
        chunk_size (Optional[int]): Download chunk size.
        progress (Optional[TransferProgress]): Object that gives ability
            to track download progress.

    Returns:
        TransferProgress: Progress object.

    """
    con = get_server_api_connection()
    return con.download_installer(
        filename=filename,
        dst_filepath=dst_filepath,
        chunk_size=chunk_size,
        progress=progress,
    )


def upload_installer(
    src_filepath: str,
    dst_filename: str,
    progress: Optional[TransferProgress] = None,
) -> requests.Response:
    """Upload installer file to server.

    Args:
        src_filepath (str): Source filepath.
        dst_filename (str): Destination filename.
        progress (Optional[TransferProgress]): Object that gives ability
            to track download progress.

    Returns:
        requests.Response: Response object.

    """
    con = get_server_api_connection()
    return con.upload_installer(
        src_filepath=src_filepath,
        dst_filename=dst_filename,
        progress=progress,
    )


def get_dependency_packages() -> DependencyPackagesDict:
    """Information about dependency packages on server.

    To download dependency package, use 'download_dependency_package'
    method and pass in 'filename'.

    Example data structure::

        {
            "packages": [
                {
                    "filename": str,
                    "platform": str,
                    "arch": Optional[str],
                    "distroShort": Optional[str],
                    "platformTag": str,
                    "checksum": str,
                    "checksumAlgorithm": str,
                    "size": int,
                    "sources": list[dict[str, Any]],
                    "supportedAddons": dict[str, str],
                    "pythonModules": dict[str, str]
                }
            ]
        }

    Returns:
        DependencyPackagesDict: Information about dependency packages
            known for server.

    """
    con = get_server_api_connection()
    return con.get_dependency_packages()


def create_dependency_package(
    filename: str,
    python_modules: dict[str, str],
    source_addons: dict[str, str],
    installer_version: str,
    checksum: str,
    checksum_algorithm: str,
    file_size: int,
    python_version: str | None = None,
    sources: Optional[list[dict[str, Any]]] = None,
    platform_name: Optional[str] = None,
    arch: Optional[str] = None,
    distro_short: Optional[str] = None,
) -> None:
    """Create dependency package on server.

    The package will be created on a server, it is also required to upload
    the package archive file (using :meth:`upload_dependency_package`).

    Args:
        filename (str): Filename of dependency package.
        python_modules (dict[str, str]): Python modules in dependency
            package::

                {"<module name>": "<module version>", ...}

        source_addons (dict[str, str]): Name of addons for which is
            dependency package created::

                {"<addon name>": "<addon version>", ...}

        installer_version (str): Version of installer for which was
            package created.
        checksum (str): Checksum of archive file where dependencies are.
        checksum_algorithm (str): Algorithm used to calculate checksum.
        file_size (Optional[int]): Size of file.
        python_version (str | None): Python version for which
            is dependency package created.
        sources (Optional[list[dict[str, Any]]]): Information about
            sources from where it is possible to get file.
        platform_name (Optional[str]): Name of platform for which is
            dependency package targeted. Default value is
            current platform.
        arch (Optional[str]): CPU architecture for which is dependency
            package targeted ('x86_64' or 'arm64'). Use 'None' for
            generic package.
        distro_short (Optional[str]): Linux distribution for which is
            dependency package targeted e.g. 'rocky9' or 'ubuntu22'.
            Only for linux packages, use 'None' for generic package.

    """
    con = get_server_api_connection()
    return con.create_dependency_package(
        filename=filename,
        python_modules=python_modules,
        source_addons=source_addons,
        installer_version=installer_version,
        checksum=checksum,
        checksum_algorithm=checksum_algorithm,
        file_size=file_size,
        python_version=python_version,
        sources=sources,
        platform_name=platform_name,
        arch=arch,
        distro_short=distro_short,
    )


def update_dependency_package(
    filename: str,
    sources: list[dict[str, Any]],
) -> None:
    """Update dependency package metadata on server.

    Args:
        filename (str): Filename of dependency package.
        sources (list[dict[str, Any]]): Information about
            sources from where it is possible to get file. Fully replaces
            existing sources.

    """
    con = get_server_api_connection()
    return con.update_dependency_package(
        filename=filename,
        sources=sources,
    )


def delete_dependency_package(
    filename: str,
    platform_name: Optional[str] = None,
) -> None:
    """Remove dependency package for specific platform.

    Args:
        filename (str): Filename of dependency package.
        platform_name (Optional[str]): Deprecated.

    """
    con = get_server_api_connection()
    return con.delete_dependency_package(
        filename=filename,
        platform_name=platform_name,
    )


def download_dependency_package(
    src_filename: str,
    dst_directory: str,
    dst_filename: str,
    platform_name: Optional[str] = None,
    chunk_size: Optional[int] = None,
    progress: Optional[TransferProgress] = None,
) -> str:
    """Download dependency package from server.

    This method requires to have authorized token available. The package
    is only downloaded.

    Args:
        src_filename (str): Filename of dependency pacakge.
            For server version 0.2.0 and lower it is name of package
            to download.
        dst_directory (str): Where the file should be downloaded.
        dst_filename (str): Name of destination filename.
        platform_name (Optional[str]): Deprecated.
        chunk_size (Optional[int]): Download chunk size.
        progress (Optional[TransferProgress]): Object that gives ability
            to track download progress.

    Returns:
        str: Filepath to downloaded file.

    """
    con = get_server_api_connection()
    return con.download_dependency_package(
        src_filename=src_filename,
        dst_directory=dst_directory,
        dst_filename=dst_filename,
        platform_name=platform_name,
        chunk_size=chunk_size,
        progress=progress,
    )


def upload_dependency_package(
    src_filepath: str,
    dst_filename: str,
    platform_name: Optional[str] = None,
    progress: Optional[TransferProgress] = None,
) -> None:
    """Upload dependency package to server.

    Args:
        src_filepath (str): Path to a package file.
        dst_filename (str): Dependency package filename or name of package
            for server version 0.2.0 or lower. Must be unique.
        platform_name (Optional[str]): Deprecated.
        progress (Optional[TransferProgress]): Object to keep track about
            upload state.

    """
    con = get_server_api_connection()
    return con.upload_dependency_package(
        src_filepath=src_filepath,
        dst_filename=dst_filename,
        platform_name=platform_name,
        progress=progress,
    )


def get_secrets() -> list[SecretDict]:
    """Get all secrets.

    Example output::

        [
            {
                "name": "secret_1",
                "value": "secret_value_1",
            },
            {
                "name": "secret_2",
                "value": "secret_value_2",
            }
        ]

    Returns:
        list[SecretDict]: List of secret entities.

    """
    con = get_server_api_connection()
    return con.get_secrets()


def get_secret(
    secret_name: str,
) -> SecretDict:
    """Get secret by name.

    Example output::

        {
            "name": "secret_name",
            "value": "secret_value",
        }

    Args:
        secret_name (str): Name of secret.

    Returns:
        dict[str, str]: Secret entity data.

    """
    con = get_server_api_connection()
    return con.get_secret(
        secret_name=secret_name,
    )


def save_secret(
    secret_name: str,
    secret_value: str,
) -> None:
    """Save secret.

    This endpoint can create and update secret.

    Args:
        secret_name (str): Name of secret.
        secret_value (str): Value of secret.

    """
    con = get_server_api_connection()
    return con.save_secret(
        secret_name=secret_name,
        secret_value=secret_value,
    )


def delete_secret(
    secret_name: str,
) -> None:
    """Delete secret by name.

    Args:
        secret_name (str): Name of secret to delete.

    """
    con = get_server_api_connection()
    return con.delete_secret(
        secret_name=secret_name,
    )


def get_actions(
    project_name: Optional[str] = None,
    entity_type: Optional[ActionEntityTypes] = None,
    entity_ids: Optional[list[str]] = None,
    entity_subtypes: Optional[list[str]] = None,
    form_data: Optional[dict[str, Any]] = None,
    *,
    variant: Optional[str] = None,
    mode: Optional[ActionModeType] = None,
) -> list[ActionManifestDict]:
    """Get actions for a context.

    Args:
        project_name (Optional[str]): Name of the project. None for global
            actions.
        entity_type (Optional[ActionEntityTypes]): Entity type where the
            action is triggered. None for global actions.
        entity_ids (Optional[list[str]]): list of entity ids where the
            action is triggered. None for global actions.
        entity_subtypes (Optional[list[str]]): list of entity subtypes
            folder types for folder ids, task types for tasks ids.
        form_data (Optional[dict[str, Any]]): Form data of the action.
        variant (Optional[str]): Settings variant.
        mode (Optional[ActionModeType]): Action modes.

    Returns:
        list[ActionManifestDict]: list of action manifests.

    """
    con = get_server_api_connection()
    return con.get_actions(
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
        entity_subtypes=entity_subtypes,
        form_data=form_data,
        variant=variant,
        mode=mode,
    )


def trigger_action(
    identifier: str,
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    entity_type: Optional[ActionEntityTypes] = None,
    entity_ids: Optional[list[str]] = None,
    entity_subtypes: Optional[list[str]] = None,
    form_data: Optional[dict[str, Any]] = None,
    *,
    variant: Optional[str] = None,
) -> ActionTriggerResponse:
    """Trigger action.

    Args:
        identifier (str): Identifier of the action.
        addon_name (str): Name of the addon.
        addon_version (str): Version of the addon.
        project_name (Optional[str]): Name of the project. None for global
            actions.
        entity_type (Optional[ActionEntityTypes]): Entity type where the
            action is triggered. None for global actions.
        entity_ids (Optional[list[str]]): list of entity ids where the
            action is triggered. None for global actions.
        entity_subtypes (Optional[list[str]]): list of entity subtypes
            folder types for folder ids, task types for tasks ids.
        form_data (Optional[dict[str, Any]]): Form data of the action.
        variant (Optional[str]): Settings variant.

    """
    con = get_server_api_connection()
    return con.trigger_action(
        identifier=identifier,
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
        entity_subtypes=entity_subtypes,
        form_data=form_data,
        variant=variant,
    )


def get_action_config(
    identifier: str,
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    entity_type: Optional[ActionEntityTypes] = None,
    entity_ids: Optional[list[str]] = None,
    entity_subtypes: Optional[list[str]] = None,
    form_data: Optional[dict[str, Any]] = None,
    *,
    variant: Optional[str] = None,
) -> ActionConfigResponse:
    """Get action configuration.

    Args:
        identifier (str): Identifier of the action.
        addon_name (str): Name of the addon.
        addon_version (str): Version of the addon.
        project_name (Optional[str]): Name of the project. None for global
            actions.
        entity_type (Optional[ActionEntityTypes]): Entity type where the
            action is triggered. None for global actions.
        entity_ids (Optional[list[str]]): list of entity ids where the
            action is triggered. None for global actions.
        entity_subtypes (Optional[list[str]]): list of entity subtypes
            folder types for folder ids, task types for tasks ids.
        form_data (Optional[dict[str, Any]]): Form data of the action.
        variant (Optional[str]): Settings variant.

    Returns:
        ActionConfigResponse: Action configuration data.

    """
    con = get_server_api_connection()
    return con.get_action_config(
        identifier=identifier,
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
        entity_subtypes=entity_subtypes,
        form_data=form_data,
        variant=variant,
    )


def set_action_config(
    identifier: str,
    addon_name: str,
    addon_version: str,
    value: dict[str, Any],
    project_name: Optional[str] = None,
    entity_type: Optional[ActionEntityTypes] = None,
    entity_ids: Optional[list[str]] = None,
    entity_subtypes: Optional[list[str]] = None,
    form_data: Optional[dict[str, Any]] = None,
    *,
    variant: Optional[str] = None,
) -> ActionConfigResponse:
    """Set action configuration.

    Args:
        identifier (str): Identifier of the action.
        addon_name (str): Name of the addon.
        addon_version (str): Version of the addon.
        value (Optional[dict[str, Any]]): Value of the action
            configuration.
        project_name (Optional[str]): Name of the project. None for global
            actions.
        entity_type (Optional[ActionEntityTypes]): Entity type where the
            action is triggered. None for global actions.
        entity_ids (Optional[list[str]]): list of entity ids where the
            action is triggered. None for global actions.
        entity_subtypes (Optional[list[str]]): list of entity subtypes
            folder types for folder ids, task types for tasks ids.
        form_data (Optional[dict[str, Any]]): Form data of the action.
        variant (Optional[str]): Settings variant.

    Returns:
        ActionConfigResponse: New action configuration data.

    """
    con = get_server_api_connection()
    return con.set_action_config(
        identifier=identifier,
        addon_name=addon_name,
        addon_version=addon_version,
        value=value,
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
        entity_subtypes=entity_subtypes,
        form_data=form_data,
        variant=variant,
    )


def take_action(
    action_token: str,
) -> ActionTakeResponse:
    """Take action metadata using an action token.

    Args:
        action_token (str): AYON launcher action token.

    Returns:
        ActionTakeResponse: Action metadata describing how to launch
            action.

    """
    con = get_server_api_connection()
    return con.take_action(
        action_token=action_token,
    )


def abort_action(
    action_token: str,
    message: Optional[str] = None,
) -> None:
    """Abort action using an action token.

    Args:
        action_token (str): AYON launcher action token.
        message (Optional[str]): Message to display in the UI.

    """
    con = get_server_api_connection()
    return con.abort_action(
        action_token=action_token,
        message=message,
    )


def get_activities(
    project_name: str,
    activity_ids: Optional[Iterable[str]] = None,
    activity_types: Optional[Iterable[ActivityType]] = None,
    entity_ids: Optional[Iterable[str]] = None,
    entity_names: Optional[Iterable[str]] = None,
    entity_type: Optional[str] = None,
    changed_after: Optional[str] = None,
    changed_before: Optional[str] = None,
    reference_types: Optional[Iterable[ActivityReferenceType]] = None,
    fields: Optional[Iterable[str]] = None,
    limit: Optional[int] = None,
    order: Optional[SortOrder] = None,
) -> Generator[dict[str, Any], None, None]:
    """Get activities from server with filtering options.

    Args:
        project_name (str): Project on which activities happened.
        activity_ids (Optional[Iterable[str]]): Activity ids.
        activity_types (Optional[Iterable[ActivityType]]): Activity types.
        entity_ids (Optional[Iterable[str]]): Entity ids.
        entity_names (Optional[Iterable[str]]): Entity names.
        entity_type (Optional[str]): Entity type.
        changed_after (Optional[str]): Return only activities changed
            after given iso datetime string.
        changed_before (Optional[str]): Return only activities changed
            before given iso datetime string.
        reference_types (Optional[Iterable[ActivityReferenceType]]):
            Reference types filter. Defaults to `['origin']`.
        fields (Optional[Iterable[str]]): Fields that should be received
            for each activity.
        limit (Optional[int]): Limit number of activities to be fetched.
        order (Optional[SortOrder]): Order activities in ascending
            or descending order. It is recommended to set 'limit'
            when used descending.

    Returns:
        Generator[dict[str, Any]]: Available activities matching filters.

    """
    con = get_server_api_connection()
    return con.get_activities(
        project_name=project_name,
        activity_ids=activity_ids,
        activity_types=activity_types,
        entity_ids=entity_ids,
        entity_names=entity_names,
        entity_type=entity_type,
        changed_after=changed_after,
        changed_before=changed_before,
        reference_types=reference_types,
        fields=fields,
        limit=limit,
        order=order,
    )


def get_activity_by_id(
    project_name: str,
    activity_id: str,
    reference_types: Optional[Iterable[ActivityReferenceType]] = None,
    fields: Optional[Iterable[str]] = None,
) -> Optional[dict[str, Any]]:
    """Get activity by id.

    Args:
        project_name (str): Project on which activity happened.
        activity_id (str): Activity id.
        reference_types: Optional[Iterable[ActivityReferenceType]]: Filter
            by reference types.
        fields (Optional[Iterable[str]]): Fields that should be received
            for each activity.

    Returns:
        Optional[dict[str, Any]]: Activity data or None if activity is not
            found.

    """
    con = get_server_api_connection()
    return con.get_activity_by_id(
        project_name=project_name,
        activity_id=activity_id,
        reference_types=reference_types,
        fields=fields,
    )


def create_activity(
    project_name: str,
    entity_id: str,
    entity_type: str,
    activity_type: ActivityType,
    activity_id: Optional[str] = None,
    body: Optional[str] = None,
    file_ids: Optional[list[str]] = None,
    timestamp: Optional[str] = None,
    data: Optional[dict[str, Any]] = None,
) -> str:
    """Create activity on a project.

    Args:
        project_name (str): Project on which activity happened.
        entity_id (str): Entity id.
        entity_type (str): Entity type.
        activity_type (ActivityType): Activity type.
        activity_id (Optional[str]): Activity id.
        body (Optional[str]): Activity body.
        file_ids (Optional[list[str]]): List of file ids attached
            to activity.
        timestamp (Optional[str]): Activity timestamp.
        data (Optional[dict[str, Any]]): Additional data.

    Returns:
        str: Activity id.

    """
    con = get_server_api_connection()
    return con.create_activity(
        project_name=project_name,
        entity_id=entity_id,
        entity_type=entity_type,
        activity_type=activity_type,
        activity_id=activity_id,
        body=body,
        file_ids=file_ids,
        timestamp=timestamp,
        data=data,
    )


def update_activity(
    project_name: str,
    activity_id: str,
    body: Optional[str] = None,
    file_ids: Optional[list[str]] = None,
    append_file_ids: Optional[bool] = False,
    data: Optional[dict[str, Any]] = None,
) -> None:
    """Update activity by id.

    Args:
        project_name (str): Project on which activity happened.
        activity_id (str): Activity id.
        body (str): Activity body.
        file_ids (Optional[list[str]]): List of file ids attached
            to activity.
        append_file_ids (Optional[bool]): Append file ids to existing
            list of file ids.
        data (Optional[dict[str, Any]]): Update data in activity.

    """
    con = get_server_api_connection()
    return con.update_activity(
        project_name=project_name,
        activity_id=activity_id,
        body=body,
        file_ids=file_ids,
        append_file_ids=append_file_ids,
        data=data,
    )


def delete_activity(
    project_name: str,
    activity_id: str,
) -> None:
    """Delete activity by id.

    Args:
        project_name (str): Project on which activity happened.
        activity_id (str): Activity id to remove.

    """
    con = get_server_api_connection()
    return con.delete_activity(
        project_name=project_name,
        activity_id=activity_id,
    )


def get_raw_activity_categories(
    project_name: str,
) -> dict[str, Any]:
    """Get activity categories available on server (raw response).

    Args:
        project_name (str): Project name to get categories for.

    Returns:
        list[str]: Available activity categories.

    """
    con = get_server_api_connection()
    return con.get_raw_activity_categories(
        project_name=project_name,
    )


def get_activity_categories(
    project_name: str,
) -> list[str]:
    """Get activity categories available on server.

    Args:
        project_name (str): Project name to get categories for.

    Returns:
        list[str]: Available activity categories.

    """
    con = get_server_api_connection()
    return con.get_activity_categories(
        project_name=project_name,
    )


def create_activity_reaction(
    project_name: str,
    activity_id: str,
    reaction: str,
) -> None:
    """React to activity."""
    con = get_server_api_connection()
    return con.create_activity_reaction(
        project_name=project_name,
        activity_id=activity_id,
        reaction=reaction,
    )


def delete_activity_reaction(
    project_name: str,
    activity_id: str,
    reaction: str,
) -> None:
    con = get_server_api_connection()
    return con.delete_activity_reaction(
        project_name=project_name,
        activity_id=activity_id,
        reaction=reaction,
    )


def suggest_entity_mention(
    project_name: str,
    entity_id: str,
    entity_type: Literal["folder", "task", "version"],
) -> dict[str, dict[str, Any]]:
    """Suggest entities for mention in activity body.

    At this moment does not change data only returns suggestions.

    Args:
        project_name (str): Project name to search in.
        entity_id (str): Entity id.
        entity_type (str): Entity type of the entity.

    Returns:
        list[dict[str, Any]]: List of suggested entities with
            their details.

    """
    con = get_server_api_connection()
    return con.suggest_entity_mention(
        project_name=project_name,
        entity_id=entity_id,
        entity_type=entity_type,
    )


def get_raw_entity_watchers(
    project_name: str,
    entity_id: str,
    entity_type: str,
) -> dict[str, Any]:
    """Get entity watchers (raw response)."""
    con = get_server_api_connection()
    return con.get_raw_entity_watchers(
        project_name=project_name,
        entity_id=entity_id,
        entity_type=entity_type,
    )


def get_entity_watchers(
    project_name: str,
    entity_id: str,
    entity_type: str,
) -> list[str]:
    """List watchers of an entity."""
    con = get_server_api_connection()
    return con.get_entity_watchers(
        project_name=project_name,
        entity_id=entity_id,
        entity_type=entity_type,
    )


def set_entity_watchers(
    project_name: str,
    entity_id: str,
    entity_type: str,
    watchers: list[str],
):
    """Change watchers of an entity."""
    con = get_server_api_connection()
    return con.set_entity_watchers(
        project_name=project_name,
        entity_id=entity_id,
        entity_type=entity_type,
        watchers=watchers,
    )


def send_activities_batch_operations(
    project_name: str,
    operations: list[dict[str, Any]],
    *,
    can_fail: bool = False,
    wait_for_events: bool = False,
    raise_on_fail: bool = True,
) -> list[dict[str, Any]]:
    """Post multiple CRUD activities operations to server.

    When multiple changes should be made on server side this is the best
    way to go. It is possible to pass multiple operations to process on a
    server side and do the changes in a transaction.

    Args:
        project_name (str): On which project should be operations
            processed.
        operations (list[dict[str, Any]]): Operations to be processed.
        can_fail (Optional[bool]): Server will try to process all
            operations even if one of them fails.
        wait_for_events (bool): Wait for events to be processed on server.
        raise_on_fail (Optional[bool]): Raise exception if an operation
            fails. You can handle failed operations on your own
            when set to 'False'.

    Raises:
        ValueError: Operations can't be converted to json string.
        FailedOperations: When output does not contain server operations
            or 'raise_on_fail' is enabled and any operation fails.

    Returns:
        list[dict[str, Any]]: Operations result with process details.

    """
    con = get_server_api_connection()
    return con.send_activities_batch_operations(
        project_name=project_name,
        operations=operations,
        can_fail=can_fail,
        wait_for_events=wait_for_events,
        raise_on_fail=raise_on_fail,
    )


def get_bundles() -> BundlesInfoDict:
    """Server bundles with basic information.

    This is example output::

        {
            "bundles": [
                {
                    "name": "my_bundle",
                    "createdAt": "2023-06-12T15:37:02.420260",
                    "installerVersion": "1.0.0",
                    "addons": {
                        "core": "1.2.3"
                    },
                    "dependencyPackages": {
                        "windows": "a_windows_package123.zip",
                        "linux": "a_linux_package123.zip",
                        "darwin": "a_mac_package123.zip",
                        "linux-rocky9-x86_64": "a_rocky9_package123.zip"
                    },
                    "isProduction": False,
                    "isStaging": False
                }
            ],
            "productionBundle": "my_bundle",
            "stagingBundle": "test_bundle"
        }

    Returns:
        dict[str, Any]: Server bundles with basic information.

    """
    con = get_server_api_connection()
    return con.get_bundles()


def create_bundle(
    name: str,
    addon_versions: dict[str, str],
    installer_version: str,
    dependency_packages: Optional[dict[str, str]] = None,
    is_production: Optional[bool] = None,
    is_staging: Optional[bool] = None,
    is_dev: Optional[bool] = None,
    dev_active_user: Optional[str] = None,
    dev_addons_config: Optional[dict[str, DevBundleAddonInfoDict]] = None,
) -> None:
    """Create bundle on server.

    Bundle cannot be changed once is created. Only isProduction, isStaging
    and dependency packages can change after creation. In case dev bundle
    is created, it is possible to change anything, but it is not possible
    to mark bundle as dev and production or staging at the same time.

    Development addon config can define custom path to client code. It is
    used only for dev bundles.

    Example of 'dev_addons_config'::

        ```json
        {
            "core": {
                "enabled": true,
                "path": "/path/to/ayon-core/client"
            }
        }
        ```

    Args:
        name (str): Name of bundle.
        addon_versions (dict[str, str]): Addon versions.
        installer_version (Union[str, None]): Installer version.
        dependency_packages (Optional[dict[str, str]]): Dependency
            package names. Keys are platform tags and values are name of
            packages. Platform tag is platform name optionally followed
            by linux distribution and CPU architecture, e.g. 'windows',
            'darwin-arm64' or 'linux-rocky9-x86_64'. Plain platform
            names are generic fallbacks.
        is_production (Optional[bool]): Bundle will be marked as
            production.
        is_staging (Optional[bool]): Bundle will be marked as staging.
        is_dev (Optional[bool]): Bundle will be marked as dev.
        dev_active_user (Optional[str]): Username that will be assigned
            to dev bundle. Can be used only if 'is_dev' is set to 'True'.
        dev_addons_config (Optional[dict[str, Any]]): Configuration for
            dev addons. Can be used only if 'is_dev' is set to 'True'.

    """
    con = get_server_api_connection()
    return con.create_bundle(
        name=name,
        addon_versions=addon_versions,
        installer_version=installer_version,
        dependency_packages=dependency_packages,
        is_production=is_production,
        is_staging=is_staging,
        is_dev=is_dev,
        dev_active_user=dev_active_user,
        dev_addons_config=dev_addons_config,
    )


def update_bundle(
    bundle_name: str,
    addon_versions: Optional[dict[str, str]] = None,
    installer_version: Optional[str] = None,
    dependency_packages: Optional[dict[str, str]] = None,
    is_production: Optional[bool] = None,
    is_staging: Optional[bool] = None,
    is_dev: Optional[bool] = None,
    dev_active_user: Optional[str] = NOT_SET,
    dev_addons_config: Optional[dict[str, DevBundleAddonInfoDict]] = None,
) -> None:
    """Update bundle on server.

    Dependency packages can be updated only for specific platform tags.
    Others will be left untouched. Use 'None' value to unset dependency
    package from bundle.

    Args:
        bundle_name (str): Name of bundle.
        addon_versions (Optional[dict[str, str]]): Addon versions,
            possible only for dev bundles.
        installer_version (Optional[str]): Installer version, possible
            only for dev bundles.
        dependency_packages (Optional[dict[str, str]]): Dependency package
            names that should be used with the bundle. Keys are platform
            tags, e.g. 'windows', 'darwin-arm64' or
            'linux-rocky9-x86_64'.
        is_production (Optional[bool]): Bundle will be marked as
            production.
        is_staging (Optional[bool]): Bundle will be marked as staging.
        is_dev (Optional[bool]): Bundle will be marked as dev.
        dev_active_user (Optional[str]): Username that will be assigned
            to dev bundle. Can be used only for dev bundles.
        dev_addons_config (Optional[dict[str, Any]]): Configuration for
            dev addons. Can be used only for dev bundles.

    """
    con = get_server_api_connection()
    return con.update_bundle(
        bundle_name=bundle_name,
        addon_versions=addon_versions,
        installer_version=installer_version,
        dependency_packages=dependency_packages,
        is_production=is_production,
        is_staging=is_staging,
        is_dev=is_dev,
        dev_active_user=dev_active_user,
        dev_addons_config=dev_addons_config,
    )


def check_bundle_compatibility(
    name: str,
    addon_versions: dict[str, str],
    installer_version: str,
    dependency_packages: Optional[dict[str, str]] = None,
    is_production: Optional[bool] = None,
    is_staging: Optional[bool] = None,
    is_dev: Optional[bool] = None,
    dev_active_user: Optional[str] = None,
    dev_addons_config: Optional[dict[str, DevBundleAddonInfoDict]] = None,
) -> dict[str, Any]:
    """Check bundle compatibility.

    Can be used as per-flight validation before creating bundle.

    Args:
        name (str): Name of bundle.
        addon_versions (dict[str, str]): Addon versions.
        installer_version (Union[str, None]): Installer version.
        dependency_packages (Optional[dict[str, str]]): Dependency
            package names. Keys are platform tags and values are name of
            packages. Platform tag is platform name optionally followed
            by linux distribution and CPU architecture, e.g. 'windows',
            'darwin-arm64' or 'linux-rocky9-x86_64'. Plain platform
            names are generic fallbacks.
        is_production (Optional[bool]): Bundle will be marked as
            production.
        is_staging (Optional[bool]): Bundle will be marked as staging.
        is_dev (Optional[bool]): Bundle will be marked as dev.
        dev_active_user (Optional[str]): Username that will be assigned
            to dev bundle. Can be used only if 'is_dev' is set to 'True'.
        dev_addons_config (Optional[dict[str, Any]]): Configuration for
            dev addons. Can be used only if 'is_dev' is set to 'True'.

    Returns:
        dict[str, Any]: Server response, with 'success' and 'issues'.

    """
    con = get_server_api_connection()
    return con.check_bundle_compatibility(
        name=name,
        addon_versions=addon_versions,
        installer_version=installer_version,
        dependency_packages=dependency_packages,
        is_production=is_production,
        is_staging=is_staging,
        is_dev=is_dev,
        dev_active_user=dev_active_user,
        dev_addons_config=dev_addons_config,
    )


def delete_bundle(
    bundle_name: str,
) -> None:
    """Delete bundle from server.

    Args:
        bundle_name (str): Name of bundle to delete.

    """
    con = get_server_api_connection()
    return con.delete_bundle(
        bundle_name=bundle_name,
    )


def get_addon_endpoint(
    addon_name: str,
    addon_version: str,
    *subpaths,
) -> str:
    """Calculate endpoint to addon route.

    Examples:
        >>> from ayon_api import ServerAPI
        >>> api = ServerAPI("https://your.url.com")
        >>> api.get_addon_url(
        ...     "example", "1.0.0", "private", "my.zip")
        'addons/example/1.0.0/private/my.zip'

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        *subpaths (str): Any amount of subpaths that are added to
            addon url.

    Returns:
        str: Final url.

    """
    con = get_server_api_connection()
    return con.get_addon_endpoint(
        addon_name,
        addon_version,
        *subpaths,
    )


def get_addons_info(
    details: bool = True,
) -> AddonsInfoDict:
    """Get information about addons available on server.

    Args:
        details (Optional[bool]): Detailed data with information how
            to get client code.

    """
    con = get_server_api_connection()
    return con.get_addons_info(
        details=details,
    )


def get_addon_url(
    addon_name: str,
    addon_version: str,
    *subpaths,
    use_rest: bool = True,
) -> str:
    """Calculate url to addon route.

    Examples:
        >>> from ayon_api import ServerAPI
        >>> api = ServerAPI("https://your.url.com")
        >>> api.get_addon_url(
        ...     "example", "1.0.0", "private", "my.zip")
        'https://your.url.com/api/addons/example/1.0.0/private/my.zip'

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        *subpaths (str): Any amount of subpaths that are added to
            addon url.
        use_rest (Optional[bool]): Use rest endpoint.

    Returns:
        str: Final url.

    """
    con = get_server_api_connection()
    return con.get_addon_url(
        addon_name,
        addon_version,
        *subpaths,
        use_rest=use_rest,
    )


def delete_addon(
    addon_name: str,
    purge: Optional[bool] = None,
) -> None:
    """Delete addon from server.

    Delete all versions of addon from server.

    Args:
        addon_name (str): Addon name.
        purge (Optional[bool]): Purge all data related to the addon.

    """
    con = get_server_api_connection()
    return con.delete_addon(
        addon_name=addon_name,
        purge=purge,
    )


def delete_addon_version(
    addon_name: str,
    addon_version: str,
    purge: Optional[bool] = None,
) -> None:
    """Delete addon version from server.

    Delete all versions of addon from server.

    Args:
        addon_name (str): Addon name.
        addon_version (str): Addon version.
        purge (Optional[bool]): Purge all data related to the addon.

    """
    con = get_server_api_connection()
    return con.delete_addon_version(
        addon_name=addon_name,
        addon_version=addon_version,
        purge=purge,
    )


def upload_addon_zip(
    src_filepath: str,
    progress: Optional[TransferProgress] = None,
):
    """Upload addon zip file to server.

    File is validated on server. If it is valid, it is installed. It will
        create an event job which can be tracked (tracking part is not
        implemented yet).

    Example output::

        {'eventId': 'a1bfbdee27c611eea7580242ac120003'}

    Args:
        src_filepath (str): Path to a zip file.
        progress (Optional[TransferProgress]): Object to keep track about
            upload state.

    Returns:
        dict[str, Any]: Response data from server.

    """
    con = get_server_api_connection()
    return con.upload_addon_zip(
        src_filepath=src_filepath,
        progress=progress,
    )


def download_addon_private_file(
    addon_name: str,
    addon_version: str,
    filename: str,
    destination_dir: str,
    destination_filename: Optional[str] = None,
    chunk_size: Optional[int] = None,
    progress: Optional[TransferProgress] = None,
) -> str:
    """Download a file from addon private files.

    This method requires to have authorized token available. Private files
    are not under '/api' restpoint.

    Args:
        addon_name (str): Addon name.
        addon_version (str): Addon version.
        filename (str): Filename in private folder on server.
        destination_dir (str): Where the file should be downloaded.
        destination_filename (Optional[str]): Name of destination
            filename. Source filename is used if not passed.
        chunk_size (Optional[int]): Download chunk size.
        progress (Optional[TransferProgress]): Object that gives ability
            to track download progress.

    Returns:
        str: Filepath to downloaded file.

    """
    con = get_server_api_connection()
    return con.download_addon_private_file(
        addon_name=addon_name,
        addon_version=addon_version,
        filename=filename,
        destination_dir=destination_dir,
        destination_filename=destination_filename,
        chunk_size=chunk_size,
        progress=progress,
    )


def get_addon_settings_schema(
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> dict[str, Any]:
    """Sudio/Project settings schema of an addon.

    Project schema may look differently as some enums are based on project
    values.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (Optional[str]): Schema for specific project or
            default studio schemas.
        variant (Optional[str]): Settings variant used as context for
            the schema. Server uses 'production' if not passed.
        site_id (Optional[str]): Site id used as context for project
            schema. Ignored if 'project_name' is not passed.

    Returns:
        dict[str, Any]: Schema of studio/project settings.

    """
    con = get_server_api_connection()
    return con.get_addon_settings_schema(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def get_addon_site_settings_schema(
    addon_name: str,
    addon_version: str,
) -> dict[str, Any]:
    """Site settings schema of an addon.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.

    Returns:
        dict[str, Any]: Schema of site settings.

    """
    con = get_server_api_connection()
    return con.get_addon_site_settings_schema(
        addon_name=addon_name,
        addon_version=addon_version,
    )


def get_addon_studio_settings(
    addon_name: str,
    addon_version: str,
    variant: Optional[str] = None,
) -> dict[str, Any]:
    """Addon studio settings.

    Receive studio settings for specific version of an addon.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        variant (Optional[Literal['production', 'staging']]): Name of
            settings variant. Used 'default_settings_variant' by default.

    Returns:
       dict[str, Any]: Addon settings.

    """
    con = get_server_api_connection()
    return con.get_addon_studio_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        variant=variant,
    )


def get_addon_project_settings(
    addon_name: str,
    addon_version: str,
    project_name: str,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    use_site: bool = True,
) -> dict[str, Any]:
    """Addon project settings.

    Receive project settings for specific version of an addon. The settings
    may be with site overrides when enabled.

    Site id is filled with current connection site id if not passed. To
    make sure any site id is used set 'use_site' to 'False'.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Name of project for which the settings are
            received.
        variant (Optional[Literal['production', 'staging']]): Name of
            settings variant. Used 'default_settings_variant' by default.
        site_id (Optional[str]): Name of site which is used for site
            overrides. Is filled with connection 'site_id' attribute
            if not passed.
        use_site (Optional[bool]): To force disable option of using site
            overrides set to 'False'. In that case won't be applied
            any site overrides.

    Returns:
        dict[str, Any]: Addon settings.

    """
    con = get_server_api_connection()
    return con.get_addon_project_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
        use_site=use_site,
    )


def get_addon_settings(
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    use_site: bool = True,
) -> dict[str, Any]:
    """Receive addon settings.

    Receive addon settings based on project name value. Some arguments may
    be ignored if 'project_name' is set to 'None'.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (Optional[str]): Name of project for which the
            settings are received. A studio settings values are received
            if is 'None'.
        variant (Optional[Literal['production', 'staging']]): Name of
            settings variant. Used 'default_settings_variant' by default.
        site_id (Optional[str]): Name of site which is used for site
            overrides. Is filled with connection 'site_id' attribute
            if not passed.
        use_site (Optional[bool]): To force disable option of using
            site overrides set to 'False'. In that case won't be applied
            any site overrides.

    Returns:
        dict[str, Any]: Addon settings.

    """
    con = get_server_api_connection()
    return con.get_addon_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
        use_site=use_site,
    )


def get_addon_site_settings(
    addon_name: str,
    addon_version: str,
    site_id: Optional[str] = None,
) -> dict[str, Any]:
    """Site settings of an addon.

    If site id is not available an empty dictionary is returned.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        site_id (Optional[str]): Name of site for which should be settings
            returned. using 'site_id' attribute if not passed.

    Returns:
        dict[str, Any]: Site settings.

    """
    con = get_server_api_connection()
    return con.get_addon_site_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        site_id=site_id,
    )


def get_bundle_settings(
    bundle_name: Optional[str] = None,
    project_name: Optional[str] = None,
    project_bundle_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    use_site: bool = True,
) -> dict[str, Any]:
    """Get complete set of settings for given data.

    If project is not passed then studio settings are returned. If variant
    is not passed 'default_settings_variant' is used. If bundle name is
    not passed then current production/staging bundle is used, based on
    variant value.

    Output contains addon settings and site settings in single dictionary.

    Todos:
        - test how it behaves if there is not any bundle.
        - test how it behaves if there is not any production/staging
            bundle.

    Example output::

        {
            "addons": [
                {
                    "name": "addon-name",
                    "version": "addon-version",
                    "settings": {...},
                    "siteSettings": {...}
                }
            ]
        }

    Returns:
        dict[str, Any]: All settings for single bundle.

    """
    con = get_server_api_connection()
    return con.get_bundle_settings(
        bundle_name=bundle_name,
        project_name=project_name,
        project_bundle_name=project_bundle_name,
        variant=variant,
        site_id=site_id,
        use_site=use_site,
    )


def get_addons_studio_settings(
    bundle_name: Optional[str] = None,
    project_bundle_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    use_site: bool = True,
    only_values: bool = True,
) -> dict[str, Any]:
    """All addons settings in one bulk.

    Warnings:
        Behavior of this function changed with AYON server version 0.3.0.
            Structure of output from server changed. If using
            'only_values=True' then output should be same as before.

    Args:
        bundle_name (Optional[str]): Name of bundle for which should be
            settings received.
        project_bundle_name (Optional[str]): Project bundle name for
            which should be settings received.
        variant (Optional[Literal['production', 'staging']]): Name of
            settings variant. Used 'default_settings_variant' by default.
        site_id (Optional[str]): Site id for which want to receive
            site overrides.
        use_site (bool): To force disable option of using site overrides
            set to 'False'. In that case won't be applied any site
            overrides.
        only_values (Optional[bool]): Output will contain only settings
            values without metadata about addons.

    Returns:
        dict[str, Any]: Settings of all addons on server.

    """
    con = get_server_api_connection()
    return con.get_addons_studio_settings(
        bundle_name=bundle_name,
        project_bundle_name=project_bundle_name,
        variant=variant,
        site_id=site_id,
        use_site=use_site,
        only_values=only_values,
    )


def get_addons_project_settings(
    project_name: str,
    bundle_name: Optional[str] = None,
    project_bundle_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    use_site: bool = True,
    only_values: bool = True,
) -> dict[str, Any]:
    """Project settings of all addons.

    Server returns information about used addon versions, so full output
    looks like:

    ```json
        {
            "settings": {...},
            "addons": {...}
        }
    ```

    The output can be limited to only values. To do so is 'only_values'
    argument which is by default set to 'True'. In that case output
    contains only value of 'settings' key.

    Warnings:
        Behavior of this function changed with AYON server version 0.3.0.
            Structure of output from server changed. If using
            'only_values=True' then output should be same as before.

    Args:
        project_name (str): Name of project for which are settings
            received.
        bundle_name (Optional[str]): Name of bundle for which should be
            settings received.
        project_bundle_name (Optional[str]): Project bundle name for which
            should be settings received.
        variant (Optional[Literal['production', 'staging']]): Name of
            settings variant. Used 'default_settings_variant' by default.
        site_id (Optional[str]): Site id for which want to receive
            site overrides.
        use_site (bool): To force disable option of using site overrides
            set to 'False'. In that case won't be applied any site
            overrides.
        only_values (Optional[bool]): Output will contain only settings
            values without metadata about addons.

    Returns:
        dict[str, Any]: Settings of all addons on server for passed
            project.

    """
    con = get_server_api_connection()
    return con.get_addons_project_settings(
        project_name=project_name,
        bundle_name=bundle_name,
        project_bundle_name=project_bundle_name,
        variant=variant,
        site_id=site_id,
        use_site=use_site,
        only_values=only_values,
    )


def get_addons_settings(
    bundle_name: Optional[str] = None,
    project_bundle_name: Optional[str] = None,
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    use_site: bool = True,
    only_values: bool = True,
) -> dict[str, Any]:
    """Universal function to receive all addon settings.

    Based on 'project_name' will receive studio settings or project
    settings. In case project is not passed is 'site_id' ignored.

    Warnings:
        Behavior of this function changed with AYON server version 0.3.0.
            Structure of output from server changed. If using
            'only_values=True' then output should be same as before.

    Args:
        bundle_name (Optional[str]): Name of bundle for which should be
            settings received.
        project_bundle_name (Optional[str]): Name of project bundle
            for which should be settings received.
        project_name (Optional[str]): Name of project for which should be
            settings received.
        variant (Optional[Literal['production', 'staging']]): Name of
            settings variant. Used 'default_settings_variant' by default.
        site_id (Optional[str]): Id of site for which want to receive
            site overrides.
        use_site (Optional[bool]): To force disable option of using site
            overrides set to 'False'. In that case won't be applied
            any site overrides.
        only_values (Optional[bool]): Only settings values will be
            returned. By default, is set to 'True'.

    """
    con = get_server_api_connection()
    return con.get_addons_settings(
        bundle_name=bundle_name,
        project_bundle_name=project_bundle_name,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
        use_site=use_site,
        only_values=only_values,
    )


def set_addon_studio_settings(
    addon_name: str,
    addon_version: str,
    settings: dict[str, Any],
    variant: Optional[str] = None,
) -> None:
    """Set studio settings of an addon.

    Server calculates studio overrides from passed settings values.
    Explicit (un)pinning of fields can be done with
        '__pinned_fields__' and '__unpinned_fields__' keys in settings.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        settings (dict[str, Any]): Full settings values.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.

    """
    con = get_server_api_connection()
    return con.set_addon_studio_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        settings=settings,
        variant=variant,
    )


def set_addon_project_settings(
    addon_name: str,
    addon_version: str,
    project_name: str,
    settings: dict[str, Any],
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Set project settings of an addon.

    Server calculates project overrides from passed settings values.
    If 'site_id' is passed then project site overrides of current user
    are set instead.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Project name.
        settings (dict[str, Any]): Full settings values.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id for which are site overrides
            set. Project overrides are set if not passed.

    """
    con = get_server_api_connection()
    return con.set_addon_project_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        settings=settings,
        variant=variant,
        site_id=site_id,
    )


def set_addon_settings(
    addon_name: str,
    addon_version: str,
    settings: dict[str, Any],
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Set studio or project settings of an addon.

    Studio settings are set if 'project_name' is not passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        settings (dict[str, Any]): Full settings values.
        project_name (Optional[str]): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Project site overrides of current user
            are set instead of project overrides. Can be used only
            with 'project_name'.

    Raises:
        ValueError: 'site_id' is passed without 'project_name'.

    """
    con = get_server_api_connection()
    return con.set_addon_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        settings=settings,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def get_addon_studio_overrides(
    addon_name: str,
    addon_version: str,
    variant: Optional[str] = None,
    as_version: Optional[str] = None,
) -> dict[str, Any]:
    """Get studio overrides of an addon.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        as_version (Optional[str]): Use overrides of different addon
            version.

    Returns:
        dict[str, Any]: Overrides information by settings path.

    """
    con = get_server_api_connection()
    return con.get_addon_studio_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        variant=variant,
        as_version=as_version,
    )


def get_addon_project_overrides(
    addon_name: str,
    addon_version: str,
    project_name: str,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    as_version: Optional[str] = None,
) -> dict[str, Any]:
    """Get project overrides of an addon.

    Output contains studio and project overrides, and site overrides
        if 'site_id' is passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to include site overrides.
        as_version (Optional[str]): Use overrides of different addon
            version.

    Returns:
        dict[str, Any]: Overrides information by settings path.

    """
    con = get_server_api_connection()
    return con.get_addon_project_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
        as_version=as_version,
    )


def get_addon_overrides(
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
    as_version: Optional[str] = None,
) -> dict[str, Any]:
    """Get studio or project overrides of an addon.

    Studio overrides are returned if 'project_name' is not passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (Optional[str]): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to include project site
            overrides. Can be used only with 'project_name'.
        as_version (Optional[str]): Use overrides of different addon
            version.

    Returns:
        dict[str, Any]: Overrides information by settings path.

    Raises:
        ValueError: 'site_id' is passed without 'project_name'.

    """
    con = get_server_api_connection()
    return con.get_addon_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
        as_version=as_version,
    )


def modify_addon_studio_overrides(
    addon_name: str,
    addon_version: str,
    action: Literal["delete", "pin"],
    path: list[str],
    variant: Optional[str] = None,
) -> None:
    """Modify studio override of an addon on a settings path.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        action (Literal["delete", "pin"]): Remove override or pin
            current value as override.
        path (list[str]): Path to settings key.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.

    """
    con = get_server_api_connection()
    return con.modify_addon_studio_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        action=action,
        path=path,
        variant=variant,
    )


def modify_addon_project_overrides(
    addon_name: str,
    addon_version: str,
    project_name: str,
    action: Literal["delete", "pin"],
    path: list[str],
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Modify project override of an addon on a settings path.

    Project site override of current user is modified if 'site_id'
        is passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Project name.
        action (Literal["delete", "pin"]): Remove override or pin
            current value as override.
        path (list[str]): Path to settings key.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to modify site overrides.

    """
    con = get_server_api_connection()
    return con.modify_addon_project_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        action=action,
        path=path,
        variant=variant,
        site_id=site_id,
    )


def modify_addon_overrides(
    addon_name: str,
    addon_version: str,
    action: Literal["delete", "pin"],
    path: list[str],
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Modify studio or project override of an addon on a settings path.

    Studio override is modified if 'project_name' is not passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        action (Literal["delete", "pin"]): Remove override or pin
            current value as override.
        path (list[str]): Path to settings key.
        project_name (Optional[str]): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Project site override of current user
            is modified instead of project override. Can be used only
            with 'project_name'.

    Raises:
        ValueError: 'site_id' is passed without 'project_name'.

    """
    con = get_server_api_connection()
    return con.modify_addon_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        action=action,
        path=path,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def delete_addon_studio_overrides(
    addon_name: str,
    addon_version: str,
    variant: Optional[str] = None,
) -> None:
    """Delete all studio overrides of an addon.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.

    """
    con = get_server_api_connection()
    return con.delete_addon_studio_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        variant=variant,
    )


def delete_addon_project_overrides(
    addon_name: str,
    addon_version: str,
    project_name: str,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Delete all project overrides of an addon.

    Project site overrides of current user are deleted if 'site_id'
        is passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to delete site overrides.

    """
    con = get_server_api_connection()
    return con.delete_addon_project_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def delete_addon_overrides(
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Delete all studio or project overrides of an addon.

    Studio overrides are deleted if 'project_name' is not passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (Optional[str]): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Project site overrides of current user
            are deleted instead of project overrides. Can be used only
            with 'project_name'.

    Raises:
        ValueError: 'site_id' is passed without 'project_name'.

    """
    con = get_server_api_connection()
    return con.delete_addon_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def get_addon_studio_raw_overrides(
    addon_name: str,
    addon_version: str,
    variant: Optional[str] = None,
) -> dict[str, Any]:
    """Get raw studio overrides of an addon.

    Raw overrides are stored data without any processing. Only admins
        can access them.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.

    Returns:
        dict[str, Any]: Raw overrides data.

    """
    con = get_server_api_connection()
    return con.get_addon_studio_raw_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        variant=variant,
    )


def get_addon_project_raw_overrides(
    addon_name: str,
    addon_version: str,
    project_name: str,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> dict[str, Any]:
    """Get raw project overrides of an addon.

    Raw overrides are stored data without any processing. Project
        overrides are accessible only by admins, project site overrides
        of current user are returned if 'site_id' is passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to get site overrides.

    Returns:
        dict[str, Any]: Raw overrides data.

    """
    con = get_server_api_connection()
    return con.get_addon_project_raw_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def get_addon_raw_overrides(
    addon_name: str,
    addon_version: str,
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> dict[str, Any]:
    """Get raw studio or project overrides of an addon.

    Studio overrides are returned if 'project_name' is not passed.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (Optional[str]): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to get project site overrides.
            Can be used only with 'project_name'.

    Returns:
        dict[str, Any]: Raw overrides data.

    Raises:
        ValueError: 'site_id' is passed without 'project_name'.

    """
    con = get_server_api_connection()
    return con.get_addon_raw_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def set_addon_studio_raw_overrides(
    addon_name: str,
    addon_version: str,
    overrides: dict[str, Any],
    variant: Optional[str] = None,
) -> None:
    """Set raw studio overrides of an addon.

    Warnings:
        Data are stored without any validation. Only admins can use
            this. Use with caution.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        overrides (dict[str, Any]): Raw overrides data.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.

    """
    con = get_server_api_connection()
    return con.set_addon_studio_raw_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        overrides=overrides,
        variant=variant,
    )


def set_addon_project_raw_overrides(
    addon_name: str,
    addon_version: str,
    project_name: str,
    overrides: dict[str, Any],
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Set raw project overrides of an addon.

    Project site overrides of current user are set if 'site_id'
        is passed.

    Warnings:
        Data are stored without any validation. Use with caution.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        project_name (str): Project name.
        overrides (dict[str, Any]): Raw overrides data.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Site id to set site overrides.

    """
    con = get_server_api_connection()
    return con.set_addon_project_raw_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        project_name=project_name,
        overrides=overrides,
        variant=variant,
        site_id=site_id,
    )


def set_addon_raw_overrides(
    addon_name: str,
    addon_version: str,
    overrides: dict[str, Any],
    project_name: Optional[str] = None,
    variant: Optional[str] = None,
    site_id: Optional[str] = None,
) -> None:
    """Set raw studio or project overrides of an addon.

    Studio overrides are set if 'project_name' is not passed.

    Warnings:
        Data are stored without any validation. Use with caution.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        overrides (dict[str, Any]): Raw overrides data.
        project_name (Optional[str]): Project name.
        variant (Optional[str]): Name of settings variant. Used
            'default_settings_variant' by default.
        site_id (Optional[str]): Project site overrides of current user
            are set instead of project overrides. Can be used only
            with 'project_name'.

    Raises:
        ValueError: 'site_id' is passed without 'project_name'.

    """
    con = get_server_api_connection()
    return con.set_addon_raw_overrides(
        addon_name=addon_name,
        addon_version=addon_version,
        overrides=overrides,
        project_name=project_name,
        variant=variant,
        site_id=site_id,
    )


def set_addon_site_settings(
    addon_name: str,
    addon_version: str,
    settings: dict[str, Any],
    site_id: Optional[str] = None,
) -> None:
    """Set site settings of an addon for current user.

    Args:
        addon_name (str): Name of addon.
        addon_version (str): Version of addon.
        settings (dict[str, Any]): Site settings values.
        site_id (Optional[str]): Site id for which are settings set.
            Using 'site_id' attribute if not passed.

    Raises:
        ValueError: If site id is not available.

    """
    con = get_server_api_connection()
    return con.set_addon_site_settings(
        addon_name=addon_name,
        addon_version=addon_version,
        settings=settings,
        site_id=site_id,
    )


def migrate_addon_settings(
    addon_name: str,
    source_version: str,
    target_version: str,
    source_variant: Optional[str] = None,
    target_variant: Optional[str] = None,
    with_projects: Optional[bool] = None,
) -> dict[str, Any]:
    """Migrate settings of an addon between addon versions.

    Args:
        addon_name (str): Name of addon.
        source_version (str): Source addon version.
        target_version (str): Target addon version.
        source_variant (Optional[str]): Source settings variant. Server
            uses 'production' if not passed.
        target_variant (Optional[str]): Target settings variant. Server
            uses 'production' if not passed.
        with_projects (Optional[bool]): Migrate also project settings.
            Server uses 'True' if not passed.

    Returns:
        dict[str, Any]: Server response with 'events' created during
            the migration.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.16.8.

    """
    con = get_server_api_connection()
    return con.migrate_addon_settings(
        addon_name=addon_name,
        source_version=source_version,
        target_version=target_version,
        source_variant=source_variant,
        target_variant=target_variant,
        with_projects=with_projects,
    )


def migrate_settings_by_bundle(
    source_bundle: str,
    target_bundle: str,
    source_variant: str,
    target_variant: str,
    with_projects: bool = True,
) -> None:
    """Migrate settings of addons from source to target bundle.

    Settings of addons present in both bundles are migrated.

    Args:
        source_bundle (str): Source bundle name.
        target_bundle (str): Target bundle name.
        source_variant (str): Source settings variant.
        target_variant (str): Target settings variant.
        with_projects (bool): Migrate also project settings.

    """
    con = get_server_api_connection()
    return con.migrate_settings_by_bundle(
        source_bundle=source_bundle,
        target_bundle=target_bundle,
        source_variant=source_variant,
        target_variant=target_variant,
        with_projects=with_projects,
    )


def get_event(
    event_id: str,
) -> Optional[dict[str, Any]]:
    """Query full event data by id.

    Events received using event server do not contain full information. To
    get the full event information is required to receive it explicitly.

    Args:
        event_id (str): Event id.

    Returns:
        dict[str, Any]: Full event data.

    """
    con = get_server_api_connection()
    return con.get_event(
        event_id=event_id,
    )


def get_events(
    topics: Optional[Iterable[str]] = None,
    event_ids: Optional[Iterable[str]] = None,
    project_names: Optional[Iterable[str]] = None,
    statuses: Optional[Iterable[EventStatus]] = None,
    users: Optional[Iterable[str]] = None,
    text_filter: Optional[str] = None,
    include_logs: Optional[bool] = None,
    has_children: Optional[bool] = None,
    newer_than: Optional[str] = None,
    older_than: Optional[str] = None,
    fields: Optional[Iterable[str]] = None,
    limit: Optional[int] = None,
    order: Optional[SortOrder] = None,
    first: Optional[int] = None,
    last: Optional[int] = None,
    states: Optional[Iterable[str]] = None,
) -> Generator[dict[str, Any], None, None]:
    """Get events from server with filtering options.

    Notes:
        Not all event happen on a project.

    Args:
        topics (Optional[Iterable[str]]): Name of topics.
        event_ids (Optional[Iterable[str]]): Event ids.
        project_names (Optional[Iterable[str]]): Project on which
            event happened.
        statuses (Optional[Iterable[EventStatus]]): Filtering by statuses.
        users (Optional[Iterable[str]]): Filtering by users
            who created/triggered an event.
        text_filter (Optional[str]): Filtering by text in event payload.
        include_logs (Optional[bool]): Query also log events.
        has_children (Optional[bool]): Event is with/without children
            events. If 'None' then all events are returned, default.
        newer_than (Optional[str]): Return only events newer than given
            iso datetime string.
        older_than (Optional[str]): Return only events older than given
            iso datetime string.
        fields (Optional[Iterable[str]]): Fields that should be received
            for each event.
        limit (Optional[int]): Limit number of events to be fetched.
        order (Optional[SortOrder]): Order events in ascending
            or descending order. It is recommended to set 'limit'
            when used descending.
        first (Optional[int]): Get first n events.
        last (Optional[int]): Get last n events.
        states (Optional[Iterable[str]]): DEPRECATED Filtering by states.
            Use 'statuses' instead.

    Returns:
        Generator[dict[str, Any]]: Available events matching filters.

    """
    con = get_server_api_connection()
    return con.get_events(
        topics=topics,
        event_ids=event_ids,
        project_names=project_names,
        statuses=statuses,
        users=users,
        text_filter=text_filter,
        include_logs=include_logs,
        has_children=has_children,
        newer_than=newer_than,
        older_than=older_than,
        fields=fields,
        limit=limit,
        order=order,
        first=first,
        last=last,
        states=states,
    )


def update_event(
    event_id: str,
    sender: Optional[str] = None,
    project_name: Optional[str] = None,
    username: Optional[str] = None,
    status: Optional[EventStatus] = None,
    description: Optional[str] = None,
    summary: Optional[dict[str, Any]] = None,
    payload: Optional[dict[str, Any]] = None,
    progress: Optional[int] = None,
    retries: Optional[int] = None,
) -> None:
    """Update event data.

    Args:
        event_id (str): Event id.
        sender (Optional[str]): New sender of event.
        project_name (Optional[str]): New project name.
        username (Optional[str]): New username.
        status (Optional[EventStatus]): New event status. Enum: "pending",
            "in_progress", "finished", "failed", "aborted", "restarted"
        description (Optional[str]): New description.
        summary (Optional[dict[str, Any]]): New summary.
        payload (Optional[dict[str, Any]]): New payload.
        progress (Optional[int]): New progress. Range [0-100].
        retries (Optional[int]): New retries.

    """
    con = get_server_api_connection()
    return con.update_event(
        event_id=event_id,
        sender=sender,
        project_name=project_name,
        username=username,
        status=status,
        description=description,
        summary=summary,
        payload=payload,
        progress=progress,
        retries=retries,
    )


def dispatch_event(
    topic: str,
    sender: Optional[str] = None,
    event_hash: Optional[str] = None,
    project_name: Optional[str] = None,
    username: Optional[str] = None,
    depends_on: Optional[str] = None,
    description: Optional[str] = None,
    summary: Optional[dict[str, Any]] = None,
    payload: Optional[dict[str, Any]] = None,
    finished: bool = True,
    store: bool = True,
    dependencies: Optional[list[str]] = None,
) -> RestApiResponse:
    """Dispatch event to server.

    Args:
        topic (str): Event topic used for filtering of listeners.
        sender (Optional[str]): Sender of event.
        event_hash (Optional[str]): Event hash.
        project_name (Optional[str]): Project name.
        depends_on (Optional[str]): Add dependency to another event.
        username (Optional[str]): Username which triggered event.
        description (Optional[str]): Description of event.
        summary (Optional[dict[str, Any]]): Summary of event that can
            be used for simple filtering on listeners.
        payload (Optional[dict[str, Any]]): Full payload of event data with
            all details.
        finished (bool): Mark event as finished on dispatch.
        store (bool): Store event in event queue for possible
            future processing otherwise is event send only
            to active listeners.
        dependencies (Optional[list[str]]): Deprecated.
            List of event id dependencies.

    Returns:
        RestApiResponse: Response from server.

    """
    con = get_server_api_connection()
    return con.dispatch_event(
        topic=topic,
        sender=sender,
        event_hash=event_hash,
        project_name=project_name,
        username=username,
        depends_on=depends_on,
        description=description,
        summary=summary,
        payload=payload,
        finished=finished,
        store=store,
        dependencies=dependencies,
    )


def create_event(
    topic: str,
    sender: Optional[str] = None,
    event_hash: Optional[str] = None,
    project_name: Optional[str] = None,
    username: Optional[str] = None,
    depends_on: Optional[str] = None,
    description: Optional[str] = None,
    summary: Optional[dict[str, Any]] = None,
    payload: Optional[dict[str, Any]] = None,
    finished: bool = True,
    store: bool = True,
    dependencies: Optional[list[str]] = None,
) -> str:
    """Dispatch event to server.

    Args:
        topic (str): Event topic used for filtering of listeners.
        sender (Optional[str]): Sender of event.
        event_hash (Optional[str]): Event hash.
        project_name (Optional[str]): Project name.
        depends_on (Optional[str]): Add dependency to another event.
        username (Optional[str]): Username which triggered event.
        description (Optional[str]): Description of event.
        summary (Optional[dict[str, Any]]): Summary of event that can
            be used for simple filtering on listeners.
        payload (Optional[dict[str, Any]]): Full payload of event data with
            all details.
        finished (bool): Mark event as finished on dispatch.
        store (bool): Store event in event queue for possible
            future processing otherwise is event send only
            to active listeners.
        dependencies (Optional[list[str]]): Deprecated.
            List of event id dependencies.

    Returns:
        str: Event id.

    """
    con = get_server_api_connection()
    return con.create_event(
        topic=topic,
        sender=sender,
        event_hash=event_hash,
        project_name=project_name,
        username=username,
        depends_on=depends_on,
        description=description,
        summary=summary,
        payload=payload,
        finished=finished,
        store=store,
        dependencies=dependencies,
    )


def delete_event(
    event_id: str,
) -> None:
    """Delete event by id.

    Supported since AYON server 1.6.0.

    Args:
        event_id (str): Event id.

    Returns:
        RestApiResponse: Response from server.

    """
    con = get_server_api_connection()
    return con.delete_event(
        event_id=event_id,
    )


def delete_events(
    events_filter: EventFilter,
) -> None:
    """Delete events matching filter.

    Requires administrator privileges.

    Example filter::

        {
            "conditions": [
                {
                    "key": "topic",
                    "value": "my.topic",
                    "operator": "eq",
                }
            ],
            "operator": "and",
        }

    Args:
        events_filter (EventFilter): Filtering conditions to find events
            to delete. For more technical specifications look to server
            backed 'ayon_server.sqlfilter.QueryFilter'.

    Raises:
        ValueError: Filter does not contain any conditions. Server would
            delete all events.

    """
    con = get_server_api_connection()
    return con.delete_events(
        events_filter=events_filter,
    )


def enroll_event_job(
    source_topic: Union[str, list[str]],
    target_topic: str,
    sender: str,
    description: Optional[str] = None,
    sequential: Optional[bool] = None,
    events_filter: Optional[EventFilter] = None,
    max_retries: Optional[int] = None,
    ignore_older_than: Optional[str] = None,
    ignore_sender_types: Optional[str] = None,
) -> Optional[EnrollEventData]:
    """Enroll job based on events.

    Enroll will find first unprocessed event with 'source_topic' and will
    create new event with 'target_topic' for it and return the new event
    data.

    Use 'sequential' to control that only single target event is created
    at same time. Creation of new target events is blocked while there is
    at least one unfinished event with target topic, when set to 'True'.
    This helps when order of events matter and more than one process using
    the same target is running at the same time.

    Make sure the new event has updated status to '"finished"' status
    when you're done with logic

    Target topic should not clash with other processes/services.

    Created target event have 'dependsOn' key where is id of source topic.

    Use-case:
        - Service 1 is creating events with topic 'my.leech'
        - Service 2 process 'my.leech' and uses target topic 'my.process'
            - this service can run on 1-n machines
            - all events must be processed in a sequence by their creation
                time and only one event can be processed at a time
            - in this case 'sequential' should be set to 'True' so only
                one machine is actually processing events, but if one goes
                down there are other that can take place
        - Service 3 process 'my.leech' and uses target topic 'my.discover'
            - this service can run on 1-n machines
            - order of events is not important
            - 'sequential' should be 'False'

    Args:
        source_topic (Union[str, list[str]]): Source topic to enroll with
            wildcards '*', or explicit list of topics.
        target_topic (str): Topic of dependent event.
        sender (str): Identifier of sender (e.g. service name or username).
        description (Optional[str]): Human readable text shown
            in target event.
        sequential (Optional[bool]): The source topic must be processed
            in sequence.
        events_filter (Optional[dict[str, Any]]): Filtering conditions
            to filter the source event. For more technical specifications
            look to server backed 'ayon_server.sqlfilter.Filter'.
            TODO: Add example of filters.
        max_retries (Optional[int]): How many times can be event retried.
            Default value is based on server (3 at the time of this PR).
        ignore_older_than (Optional[int]): Ignore events older than
            given number in days.
        ignore_sender_types (Optional[list[str]]): Ignore events triggered
            by given sender types.

    Returns:
        Optional[EnrollEventData]: None if there is no event matching
            filters. Created event with 'target_topic'.

    """
    con = get_server_api_connection()
    return con.enroll_event_job(
        source_topic=source_topic,
        target_topic=target_topic,
        sender=sender,
        description=description,
        sequential=sequential,
        events_filter=events_filter,
        max_retries=max_retries,
        ignore_older_than=ignore_older_than,
        ignore_sender_types=ignore_sender_types,
    )


def get_attributes_schema(
    use_cache: bool = True,
) -> AttributesSchemaDict:
    con = get_server_api_connection()
    return con.get_attributes_schema(
        use_cache=use_cache,
    )


def reset_attributes_schema() -> None:
    """Reset attributes schema cache.

    DEPRECATED:
        Use 'reset_attributes_cache' instead.

    """
    con = get_server_api_connection()
    return con.reset_attributes_schema()


def reset_attributes_cache() -> None:
    con = get_server_api_connection()
    return con.reset_attributes_cache()


def set_attributes_cache_timeout(
    timeout: int,
) -> None:
    con = get_server_api_connection()
    return con.set_attributes_cache_timeout(
        timeout=timeout,
    )


def set_attribute_config(
    attribute_name: str,
    data: AttributeSchemaDataDict,
    scope: list[AttributeScope],
    position: Optional[int] = None,
    builtin: bool = False,
) -> None:
    con = get_server_api_connection()
    return con.set_attribute_config(
        attribute_name=attribute_name,
        data=data,
        scope=scope,
        position=position,
        builtin=builtin,
    )


def delete_attribute_config(
    attribute_name: str,
) -> None:
    """Remove attribute from server.

    This can't be un-done, please use carefully.

    Args:
        attribute_name (str): Name of attribute to remove.

    """
    con = get_server_api_connection()
    return con.delete_attribute_config(
        attribute_name=attribute_name,
    )


def remove_attribute_config(
    attribute_name: str,
) -> None:
    """Remove attribute from server.

    DEPRECATED: Use 'delete_attribute_config' instead.

    Args:
        attribute_name (str): Name of attribute to remove.

    """
    con = get_server_api_connection()
    return con.remove_attribute_config(
        attribute_name=attribute_name,
    )


def get_attributes_for_type(
    entity_type: AttributeScope,
) -> dict[str, AttributeSchemaDataDict]:
    """Get attribute schemas available for an entity type.

    Example::

        ```
        # Example attribute schema
        {
            # Common
            "type": "integer",
            "title": "Clip Out",
            "description": null,
            "example": 1,
            "default": 1,
            # These can be filled based on value of 'type'
            "gt": null,
            "ge": null,
            "lt": null,
            "le": null,
            "minLength": null,
            "maxLength": null,
            "minItems": null,
            "maxItems": null,
            "regex": null,
            "enum": null
        }
        ```

    Args:
        entity_type (str): Entity type for which should be attributes
            received.

    Returns:
        dict[str, dict[str, Any]]: Attribute schemas that are available
            for entered entity type.

    """
    con = get_server_api_connection()
    return con.get_attributes_for_type(
        entity_type=entity_type,
    )


def get_attributes_fields_for_type(
    entity_type: AttributeScope,
) -> set[str]:
    """Prepare attribute fields for entity type.

    DEPRECATED: Field 'attrib' is marked as deprecated and should not be
        used for GraphQL queries.

    Returns:
        set[str]: Attributes fields for entity type.

    """
    con = get_server_api_connection()
    return con.get_attributes_fields_for_type(
        entity_type=entity_type,
    )


def get_project_anatomy_presets() -> list[AnatomyPresetDict]:
    """Anatomy presets available on server.

    Content has basic information about presets. Example output::

        [
            {
                "name": "netflix_VFX",
                "primary": false,
                "version": "1.0.0"
            },
            {
                ...
            },
            ...
        ]

    Returns:
        list[dict[str, str]]: Anatomy presets available on server.

    """
    con = get_server_api_connection()
    return con.get_project_anatomy_presets()


def get_default_anatomy_preset_name() -> str:
    """Name of default anatomy preset.

    Primary preset is used as default preset. But when primary preset is
    not set a built-in is used instead. Built-in preset is named '_'.

    Returns:
        str: Name of preset that can be used by
            'get_project_anatomy_preset'.

    """
    con = get_server_api_connection()
    return con.get_default_anatomy_preset_name()


def get_project_anatomy_preset(
    preset_name: Optional[str] = None,
) -> AnatomyPresetDict:
    """Anatomy preset values by name.

    Get anatomy preset values by preset name. Primary preset is returned
    if preset name is set to 'None'.

    Args:
        preset_name (Optional[str]): Preset name.

    Returns:
        AnatomyPresetDict: Anatomy preset values.

    """
    con = get_server_api_connection()
    return con.get_project_anatomy_preset(
        preset_name=preset_name,
    )


def get_built_in_anatomy_preset() -> AnatomyPresetDict:
    """Get built-in anatomy preset.

    Returns:
        AnatomyPresetDict: Built-in anatomy preset.

    """
    con = get_server_api_connection()
    return con.get_built_in_anatomy_preset()


def get_build_in_anatomy_preset() -> AnatomyPresetDict:
    con = get_server_api_connection()
    return con.get_build_in_anatomy_preset()


def get_anatomy_schema() -> dict[str, Any]:
    """Get anatomy JSON schema.

    The schema is used to display the anatomy preset editor form.

    Returns:
        dict[str, Any]: Anatomy JSON schema.

    """
    con = get_server_api_connection()
    return con.get_anatomy_schema()


def save_project_anatomy_preset(
    preset_name: str,
    preset: AnatomyPresetDict,
) -> None:
    """Create or update anatomy preset.

    Built-in preset '__builtin__' and primary preset reference
        '__primary__' cannot be updated.

    Args:
        preset_name (str): Anatomy preset name.
        preset (AnatomyPresetDict): Anatomy preset values.

    """
    con = get_server_api_connection()
    return con.save_project_anatomy_preset(
        preset_name=preset_name,
        preset=preset,
    )


def rename_project_anatomy_preset(
    preset_name: str,
    new_preset_name: str,
) -> None:
    """Rename anatomy preset.

    Args:
        preset_name (str): Current anatomy preset name.
        new_preset_name (str): New anatomy preset name.

    """
    con = get_server_api_connection()
    return con.rename_project_anatomy_preset(
        preset_name=preset_name,
        new_preset_name=new_preset_name,
    )


def delete_project_anatomy_preset(
    preset_name: str,
) -> None:
    """Delete anatomy preset.

    Args:
        preset_name (str): Anatomy preset name.

    """
    con = get_server_api_connection()
    return con.delete_project_anatomy_preset(
        preset_name=preset_name,
    )


def set_primary_anatomy_preset(
    preset_name: str,
) -> None:
    """Set anatomy preset as primary.

    Primary preset is used as default preset for new projects. Use
        preset name '_' to unset any primary preset (built-in preset
        is used as default).

    Args:
        preset_name (str): Anatomy preset name.

    """
    con = get_server_api_connection()
    return con.set_primary_anatomy_preset(
        preset_name=preset_name,
    )


def unset_primary_anatomy_preset(
    preset_name: str,
) -> None:
    """Unset primary flag of anatomy preset.

    Args:
        preset_name (str): Anatomy preset name.

    """
    con = get_server_api_connection()
    return con.unset_primary_anatomy_preset(
        preset_name=preset_name,
    )


def get_rest_project(
    project_name: str,
) -> Optional[ProjectDict]:
    """Query project by name.

    This call returns project with anatomy data.

    Args:
        project_name (str): Name of project.

    Returns:
        Optional[ProjectDict]: Project entity data or 'None' if
            project was not found.

    """
    con = get_server_api_connection()
    return con.get_rest_project(
        project_name=project_name,
    )


def get_rest_projects(
    active: Optional[bool] = True,
    library: Optional[bool] = None,
    include_skeleton: bool = False,
) -> Generator[ProjectDict, None, None]:
    """Query available project entities.

    User must be logged in.

    Args:
        active (Optional[bool]): Filter active/inactive projects. Both
            are returned if 'None' is passed.
        library (Optional[bool]): Filter standard/library projects. Both
            are returned if 'None' is passed.
        include_skeleton (bool): Include skeleton projects.

    Returns:
        Generator[ProjectDict, None, None]: Available projects.

    """
    con = get_server_api_connection()
    return con.get_rest_projects(
        active=active,
        library=library,
        include_skeleton=include_skeleton,
    )


def get_rest_projects_list(
    active: Optional[bool] = True,
    library: Optional[bool] = None,
    include_skeleton: bool = False,
) -> list[ProjectListDict]:
    """Receive available projects.

    User must be logged in.

    Args:
        active (Optional[bool]): Filter active/inactive projects. Both
            are returned if 'None' is passed.
        library (Optional[bool]): Filter standard/library projects. Both
            are returned if 'None' is passed.
        include_skeleton (bool): Include skeleton projects.

    Returns:
        list[ProjectListDict]: List of available projects.

    """
    con = get_server_api_connection()
    return con.get_rest_projects_list(
        active=active,
        library=library,
        include_skeleton=include_skeleton,
    )


def get_project_names(
    active: Optional[bool] = True,
    library: Optional[bool] = None,
    include_skeleton: bool = False,
) -> list[str]:
    """Receive available project names.

    User must be logged in.

    Args:
        active (Optional[bool]): Filter active/inactive projects. Both
            are returned if 'None' is passed.
        library (Optional[bool]): Filter standard/library projects. Both
            are returned if 'None' is passed.
        include_skeleton (bool): Include skeleton projects.

    Returns:
        list[str]: List of available project names.

    """
    con = get_server_api_connection()
    return con.get_project_names(
        active=active,
        library=library,
        include_skeleton=include_skeleton,
    )


def get_projects(
    active: Optional[bool] = True,
    library: Optional[bool] = None,
    include_skeleton: bool = False,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Generator[ProjectDict, None, None]:
    """Get projects.

    Args:
        active (Optional[bool]): Filter active or inactive projects.
            Filter is disabled when 'None' is passed.
        library (Optional[bool]): Filter library projects. Filter is
            disabled when 'None' is passed.
        include_skeleton (bool): Include skeleton projects.
        fields (Optional[Iterable[str]]): fields to be queried
            for project.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Generator[ProjectDict, None, None]: Queried projects.

    """
    con = get_server_api_connection()
    return con.get_projects(
        active=active,
        library=library,
        include_skeleton=include_skeleton,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_project(
    project_name: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[ProjectDict]:
    """Get project.

    Args:
        project_name (str): Name of project.
        fields (Optional[Iterable[str]]): fields to be queried
            for project.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[ProjectDict]: Project entity data or None
            if project was not found.

    """
    con = get_server_api_connection()
    return con.get_project(
        project_name=project_name,
        fields=fields,
        own_attributes=own_attributes,
    )


def create_project(
    project_name: str,
    project_code: str,
    library_project: bool = False,
    preset_name: Optional[str] = None,
    data: dict[str, Any] | None = None,
    skeleton: bool = False,
) -> ProjectDict:
    """Create project using AYON settings.

    This project creation function is not validating project entity on
    creation. It is because project entity is created blindly with only
    minimum required information about project which is name and code.

    Entered project name must be unique and project must not exist yet.

    Note:
        This function is here to be OP v4 ready but in v3 has more logic
            to do. That's why inner imports are in the body.

    Args:
        project_name (str): New project name. Should be unique.
        project_code (str): Project's code should be unique too.
        library_project (Optional[bool]): Project is library project.
        preset_name (Optional[str]): Name of anatomy preset. Default is
            used if not passed.
        data (dict[str, Any]): Project data.
        skeleton (bool): Project is skeleton project.

    Raises:
        ValueError: When project name already exists.

    Returns:
        ProjectDict: Created project entity.

    """
    con = get_server_api_connection()
    return con.create_project(
        project_name=project_name,
        project_code=project_code,
        library_project=library_project,
        preset_name=preset_name,
        data=data,
        skeleton=skeleton,
    )


def update_project(
    project_name: str,
    library: Optional[bool] = None,
    folder_types: Optional[list[dict[str, Any]]] = None,
    task_types: Optional[list[dict[str, Any]]] = None,
    link_types: Optional[list[dict[str, Any]]] = None,
    statuses: Optional[list[dict[str, Any]]] = None,
    tags: Optional[list[dict[str, Any]]] = None,
    config: Optional[dict[str, Any]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    active: Optional[bool] = None,
    project_code: Optional[str] = None,
    **changes,
) -> None:
    """Update project entity on server.

    Args:
        project_name (str): Name of project.
        library (Optional[bool]): Change library state.
        folder_types (Optional[list[dict[str, Any]]]): Folder type
            definitions.
        task_types (Optional[list[dict[str, Any]]]): Task type
            definitions.
        link_types (Optional[list[dict[str, Any]]]): Link type
            definitions.
        statuses (Optional[list[dict[str, Any]]]): Status definitions.
        tags (Optional[list[dict[str, Any]]]): List of tags available to
            set on entities.
        config (Optional[dict[str, Any]]): Project anatomy config
            with templates and roots.
        attrib (Optional[dict[str, Any]]): Project attributes to change.
        data (Optional[dict[str, Any]]): Custom data of a project. This
            value will 100% override project data.
        active (Optional[bool]): Change active state of a project.
        project_code (Optional[str]): Change project code. Not recommended
            during production.
        **changes: Other changed keys based on Rest API documentation.

    """
    con = get_server_api_connection()
    return con.update_project(
        project_name=project_name,
        library=library,
        folder_types=folder_types,
        task_types=task_types,
        link_types=link_types,
        statuses=statuses,
        tags=tags,
        config=config,
        attrib=attrib,
        data=data,
        active=active,
        project_code=project_code,
        **changes,
    )


def delete_project(
    project_name: str,
):
    """Delete project from server.

    This will completely remove project from server without any step back.

    Args:
        project_name (str): Project name that will be removed.

    """
    con = get_server_api_connection()
    return con.delete_project(
        project_name=project_name,
    )


def rename_project(
    project_name: str,
    new_project_name: str,
    new_project_code: Optional[str] = None,
) -> None:
    """Rename project.

    Args:
        project_name (str): Current project name.
        new_project_name (str): New project name.
        new_project_code (Optional[str]): New project code. Project code
            is unchanged if not passed.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.15.0.

    """
    con = get_server_api_connection()
    return con.rename_project(
        project_name=project_name,
        new_project_name=new_project_name,
        new_project_code=new_project_code,
    )


def get_project_anatomy(
    project_name: str,
) -> AnatomyPresetDict:
    """Get project anatomy.

    Args:
        project_name (str): Project name.

    Returns:
        AnatomyPresetDict: Project anatomy in anatomy preset format.

    """
    con = get_server_api_connection()
    return con.get_project_anatomy(
        project_name=project_name,
    )


def set_project_anatomy(
    project_name: str,
    anatomy: AnatomyPresetDict,
) -> None:
    """Set project anatomy.

    Args:
        project_name (str): Project name.
        anatomy (AnatomyPresetDict): Anatomy data in anatomy
            preset format.

    """
    con = get_server_api_connection()
    return con.set_project_anatomy(
        project_name=project_name,
        anatomy=anatomy,
    )


def get_project_stats(
    project_name: str,
) -> dict[str, Any]:
    """Get project statistics.

    Example output::

        {
            "counts": {
                "folders": 10,
                "products": 20,
                "versions": 30,
                "representations": 40,
                "tasks": 50
            }
        }

    Args:
        project_name (str): Project name.

    Returns:
        dict[str, Any]: Project statistics.

    """
    con = get_server_api_connection()
    return con.get_project_stats(
        project_name=project_name,
    )


def get_project_tags(
    project_name: str,
) -> dict[str, list[str]]:
    """Get tags used on entities in project.

    Example output::

        {
            "folders": ["tag1"],
            "tasks": [],
            "products": [],
            "versions": ["tag2"],
            "representations": [],
            "workfiles": []
        }

    Args:
        project_name (str): Project name.

    Returns:
        dict[str, list[str]]: Used tags by entity type (plural).

    """
    con = get_server_api_connection()
    return con.get_project_tags(
        project_name=project_name,
    )


def get_project_bundle(
    project_name: str,
    variant: str = 'production',
) -> dict[str, Any]:
    """Get project bundle information.

    Information contains addon versions used by project, installer
        version, dependency packages and available options for each.

    Args:
        project_name (str): Project name.
        variant (str): Bundle variant 'production' or 'staging'.

    Returns:
        dict[str, Any]: Project bundle information.

    """
    con = get_server_api_connection()
    return con.get_project_bundle(
        project_name=project_name,
        variant=variant,
    )


def set_project_bundle(
    project_name: str,
    addons: dict[str, Optional[str]],
    installer_version: Optional[str] = None,
    dependency_packages: Optional[dict[str, Optional[str]]] = None,
    variant: str = 'production',
) -> None:
    """Set (freeze) project bundle.

    Args:
        project_name (str): Project name.
        addons (dict[str, Optional[str]]): Addon versions by addon name.
            Use 'None' to disable an addon.
        installer_version (Optional[str]): Installer version.
        dependency_packages (Optional[dict[str, Optional[str]]]):
            Dependency package names by platform name.
        variant (str): Bundle variant 'production' or 'staging'.

    """
    con = get_server_api_connection()
    return con.set_project_bundle(
        project_name=project_name,
        addons=addons,
        installer_version=installer_version,
        dependency_packages=dependency_packages,
        variant=variant,
    )


def unset_project_bundle(
    project_name: str,
    variant: str = 'production',
) -> None:
    """Unset (unfreeze) project bundle.

    Args:
        project_name (str): Project name.
        variant (str): Bundle variant 'production' or 'staging'.

    """
    con = get_server_api_connection()
    return con.unset_project_bundle(
        project_name=project_name,
        variant=variant,
    )


def get_project_entity_uris(
    project_name: str,
    entity_type: str,
    entity_ids: Iterable[str],
) -> list[dict[str, str]]:
    """Get AYON URIs for project entities.

    Example output::

        [
            {
                "id": "0254c370005811ee9a740242ac130004",
                "uri": "ayon+entity://demo/assets/hero"
            },
            ...
        ]

    Args:
        project_name (str): Project name.
        entity_type (str): Entity type, e.g. 'folder', 'task',
            'product', 'version', 'representation' or 'workfile'.
        entity_ids (Iterable[str]): Entity ids.

    Returns:
        list[dict[str, str]]: Entity URIs with entity ids.

    """
    con = get_server_api_connection()
    return con.get_project_entity_uris(
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
    )


def resolve_uris(
    uris: Iterable[str],
    resolve_roots: bool = False,
    path_only: bool = False,
    site_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Resolve AYON URIs to entities.

    Each URI starts with 'ayon://{project_name}/{path}' with optional
        query arguments 'product', 'version', 'representation' or
        'task', 'workfile'.

    Example output::

        [
            {
                "uri": "ayon://demo/assets/hero?product=modelMain",
                "entities": [
                    {
                        "projectName": "demo",
                        "folderId": "0254c370005811ee9a740242ac130004",
                        "productId": "0255ce50005811ee9a740242ac130004",
                        "target": "product"
                    }
                ]
            },
            ...
        ]

    Args:
        uris (Iterable[str]): AYON URIs to resolve.
        resolve_roots (bool): Resolve roots in representation paths.
            Requires site id.
        path_only (bool): Return only file paths of entities.
        site_id (Optional[str]): Site id used to resolve roots. Site id
            set on connection is used if not passed.

    Returns:
        list[dict[str, Any]]: Resolved URIs.

    """
    con = get_server_api_connection()
    return con.resolve_uris(
        uris=uris,
        resolve_roots=resolve_roots,
        path_only=path_only,
        site_id=site_id,
    )


def get_project_file_info(
    project_name: str,
    file_id: str,
) -> dict[str, Any]:
    """Get information about project file.

    Example output::

        {
            "size": 1024,
            "filename": "image.png",
            "contentType": "image/png",
            "mediaInfo": None
        }

    Args:
        project_name (str): Project name.
        file_id (str): File id.

    Returns:
        dict[str, Any]: File information.

    """
    con = get_server_api_connection()
    return con.get_project_file_info(
        project_name=project_name,
        file_id=file_id,
    )


def get_raw_project_folders() -> dict[str, Any]:
    """Get project folders (raw data)."""
    con = get_server_api_connection()
    return con.get_raw_project_folders()


def get_project_folders() -> list[dict[str, Any]]:
    con = get_server_api_connection()
    return con.get_project_folders()


def create_project_folder(
    label: str,
    parent_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> str:
    """Create project folder."""
    con = get_server_api_connection()
    return con.create_project_folder(
        label=label,
        parent_id=parent_id,
        data=data,
    )


def update_project_folder(
    folder_id: str,
    label: str | None = None,
    parent_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    con = get_server_api_connection()
    return con.update_project_folder(
        folder_id=folder_id,
        label=label,
        parent_id=parent_id,
        data=data,
    )


def set_project_folders_order(
    folder_ids: list[str],
) -> None:
    """Set project folders order."""
    con = get_server_api_connection()
    return con.set_project_folders_order(
        folder_ids=folder_ids,
    )


def assign_projects_to_project_folder(
    folder_id: str,
    project_names: list[str],
) -> None:
    """Assign project folder to project."""
    con = get_server_api_connection()
    return con.assign_projects_to_project_folder(
        folder_id=folder_id,
        project_names=project_names,
    )


def delete_project_folder(
    folder_id: str,
):
    """Delete project folder."""
    con = get_server_api_connection()
    return con.delete_project_folder(
        folder_id=folder_id,
    )


def get_project_root_overrides(
    project_name: str,
) -> dict[str, dict[str, str]]:
    """Root overrides per site name.

    Method is based on logged user and can't be received for any other
        user on server.

    Output will contain only roots per site id used by logged user.

    Args:
        project_name (str): Name of project.

    Returns:
         dict[str, dict[str, str]]: Root values by root name by site id.

    """
    con = get_server_api_connection()
    return con.get_project_root_overrides(
        project_name=project_name,
    )


def get_project_roots_by_site(
    project_name: str,
) -> dict[str, dict[str, str]]:
    """Root overrides per site name.

    Method is based on logged user and can't be received for any other
    user on server.

    Output will contain only roots per site id used by logged user.

    Deprecated:
        Use 'get_project_root_overrides' instead. Function
            deprecated since 1.0.6

    Args:
        project_name (str): Name of project.

    Returns:
         dict[str, dict[str, str]]: Root values by root name by site id.

    """
    con = get_server_api_connection()
    return con.get_project_roots_by_site(
        project_name=project_name,
    )


def get_project_root_overrides_by_site_id(
    project_name: str,
    site_id: Optional[str] = None,
) -> dict[str, str]:
    """Root overrides for site.

    If site id is not passed a site set in current api object is used
    instead.

    Args:
        project_name (str): Name of project.
        site_id (Optional[str]): Site id for which want to receive
            site overrides.

    Returns:
        dict[str, str]: Root values by root name or None if
            site does not have overrides.

    """
    con = get_server_api_connection()
    return con.get_project_root_overrides_by_site_id(
        project_name=project_name,
        site_id=site_id,
    )


def set_project_root_overrides(
    project_name: str,
    site_id: str,
    roots: dict[str, Optional[str]],
) -> None:
    """Set root overrides of logged user for a site.

    Roots defined in project anatomy with empty value are removed,
        and all overrides for the site are removed if no root value
        is left.

    Args:
        project_name (str): Project name.
        site_id (str): Site id for which overrides are set.
        roots (dict[str, Optional[str]]): Root values by root name.

    """
    con = get_server_api_connection()
    return con.set_project_root_overrides(
        project_name=project_name,
        site_id=site_id,
        roots=roots,
    )


def get_project_roots_for_site(
    project_name: str,
    site_id: Optional[str] = None,
) -> dict[str, str]:
    """Root overrides for site.

    If site id is not passed a site set in current api object is used
    instead.

    Deprecated:
        Use 'get_project_root_overrides_by_site_id' instead. Function
            deprecated since 1.0.6
    Args:
        project_name (str): Name of project.
        site_id (Optional[str]): Site id for which want to receive
            site overrides.

    Returns:
        dict[str, str]: Root values by root name, root name is not
            available if it does not have overrides.

    """
    con = get_server_api_connection()
    return con.get_project_roots_for_site(
        project_name=project_name,
        site_id=site_id,
    )


def get_project_roots_by_site_id(
    project_name: str,
    site_id: Optional[str] = None,
) -> dict[str, str]:
    """Root values for a site.

    If site id is not passed a site set in current api object is used
    instead. If site id is not available, default roots are returned
    for current platform.

    Args:
        project_name (str): Name of project.
        site_id (Optional[str]): Site id for which want to receive
            root values.

    Returns:
        dict[str, str]: Root values.

    """
    con = get_server_api_connection()
    return con.get_project_roots_by_site_id(
        project_name=project_name,
        site_id=site_id,
    )


def get_project_roots_by_platform(
    project_name: str,
    platform_name: Optional[str] = None,
) -> dict[str, str]:
    """Root values for a site.

    If platform name is not passed current platform name is used instead.

    This function does return root values without site overrides. It is
        possible to use the function to receive default root values.

    Args:
        project_name (str): Name of project.
        platform_name (Optional[Literal["windows", "linux", "darwin"]]):
            Platform name for which want to receive root values. Current
            platform name is used if not passed.

    Returns:
        dict[str, str]: Root values.

    """
    con = get_server_api_connection()
    return con.get_project_roots_by_platform(
        project_name=project_name,
        platform_name=platform_name,
    )


def get_rest_folder(
    project_name: str,
    folder_id: str,
) -> Optional[FolderDict]:
    con = get_server_api_connection()
    return con.get_rest_folder(
        project_name=project_name,
        folder_id=folder_id,
    )


def get_rest_folders(
    project_name: str,
    include_attrib: bool = False,
) -> list[FlatFolderDict]:
    """Get simplified flat list of all project folders.

    Get all project folders in single REST call. This can be faster than
        using 'get_folders' method which is using GraphQl, but does not
        allow any filtering, and set of fields is defined
        by server backend.

    Example::

        [
            {
                "id": "112233445566",
                "parentId": "112233445567",
                "path": "/root/parent/child",
                "parents": ["root", "parent"],
                "name": "child",
                "label": "Child",
                "folderType": "Folder",
                "hasTasks": False,
                "hasChildren": False,
                "taskNames": [
                    "Compositing",
                ],
                "status": "In Progress",
                "attrib": {},
                "ownAttrib": [],
                "updatedAt": "2023-06-12T15:37:02.420260",
            },
            ...
        ]

    Args:
        project_name (str): Project name.
        include_attrib (Optional[bool]): Include attribute values
            in output. Slower to query.

    Returns:
        list[FlatFolderDict]: List of folder entities.

    """
    con = get_server_api_connection()
    return con.get_rest_folders(
        project_name=project_name,
        include_attrib=include_attrib,
    )


def get_folders_hierarchy(
    project_name: str,
    search_string: Optional[str] = None,
    folder_types: Optional[Iterable[str]] = None,
) -> ProjectHierarchyDict:
    """Get project hierarchy.

    All folders in project in hierarchy data structure.

    Example output:
        {
            "hierarchy": [
                {
                    "id": "...",
                    "name": "...",
                    "label": "...",
                    "status": "...",
                    "folderType": "...",
                    "hasTasks": False,
                    "taskNames": [],
                    "parents": [],
                    "parentId": None,
                    "children": [...children folders...]
                },
                ...
            ]
        }

    Args:
        project_name (str): Project where to look for folders.
        search_string (Optional[str]): Search string to filter folders.
        folder_types (Optional[Iterable[str]]): Folder types to filter.

    Returns:
        dict[str, Any]: Response data from server.

    """
    con = get_server_api_connection()
    return con.get_folders_hierarchy(
        project_name=project_name,
        search_string=search_string,
        folder_types=folder_types,
    )


def get_folders_rest(
    project_name: str,
    include_attrib: bool = False,
) -> list[FlatFolderDict]:
    """Get simplified flat list of all project folders.

    Get all project folders in single REST call. This can be faster than
        using 'get_folders' method which is using GraphQl, but does not
        allow any filtering, and set of fields is defined
        by server backend.

    Example::

        [
            {
                "id": "112233445566",
                "parentId": "112233445567",
                "path": "/root/parent/child",
                "parents": ["root", "parent"],
                "name": "child",
                "label": "Child",
                "folderType": "Folder",
                "hasTasks": False,
                "hasChildren": False,
                "taskNames": [
                    "Compositing",
                ],
                "status": "In Progress",
                "attrib": {},
                "ownAttrib": [],
                "updatedAt": "2023-06-12T15:37:02.420260",
            },
            ...
        ]

    Deprecated:
        Use 'get_rest_folders' instead. Function was renamed to match
            other rest functions, like 'get_rest_folder',
            'get_rest_project' etc. .
        Will be removed in '1.0.7' or '1.1.0'.

    Args:
        project_name (str): Project name.
        include_attrib (Optional[bool]): Include attribute values
            in output. Slower to query.

    Returns:
        list[FlatFolderDict]: List of folder entities.

    """
    con = get_server_api_connection()
    return con.get_folders_rest(
        project_name=project_name,
        include_attrib=include_attrib,
    )


def get_folders(
    project_name: str,
    folder_ids: Optional[Iterable[str]] = None,
    folder_paths: Optional[Iterable[str]] = None,
    folder_names: Optional[Iterable[str]] = None,
    folder_types: Optional[Iterable[str]] = None,
    parent_ids: Optional[Iterable[str]] = None,
    folder_path_regex: Optional[str] = None,
    has_products: Optional[bool] = None,
    has_tasks: Optional[bool] = None,
    has_children: Optional[bool] = None,
    statuses: Optional[Iterable[str]] = None,
    assignees_all: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    has_links: Optional[bool] = None,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Generator[FolderDict, None, None]:
    """Query folders from server.

    Todos:
        Folder name won't be unique identifier, so we should add
            folder path filtering.

    Notes:
        Filter 'active' don't have direct filter in GraphQl.

    Args:
        project_name (str): Name of project.
        folder_ids (Optional[Iterable[str]]): Folder ids to filter.
        folder_paths (Optional[Iterable[str]]): Folder paths used
            for filtering.
        folder_names (Optional[Iterable[str]]): Folder names used
            for filtering.
        folder_types (Optional[Iterable[str]]): Folder types used
            for filtering.
        parent_ids (Optional[Iterable[str]]): Ids of folder parents.
            Use 'None' if folder is direct child of project.
        folder_path_regex (Optional[str]): Folder path regex used
            for filtering.
        has_products (Optional[bool]): Filter folders with/without
            products. Ignored when None, default behavior.
        has_tasks (Optional[bool]): Filter folders with/without
            tasks. Ignored when None, default behavior.
        has_children (Optional[bool]): Filter folders with/without
            children. Ignored when None, default behavior.
        statuses (Optional[Iterable[str]]): Folder statuses used
            for filtering.
        assignees_all (Optional[Iterable[str]]): Filter by assigness
            on children tasks. Task must have all of passed assignees.
        tags (Optional[Iterable[str]]): Folder tags used
            for filtering.
        active (Optional[bool]): Filter active/inactive folders.
            Both are returned if is set to None.
        has_links (Optional[Literal[IN, OUT, ANY]]): Filter
            representations with IN/OUT/ANY links.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
        fields (Optional[Iterable[str]]): Fields to be queried for
            folder. All possible folder fields are returned
            if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Generator[FolderDict, None, None]: Queried folder entities.

    """
    con = get_server_api_connection()
    return con.get_folders(
        project_name=project_name,
        folder_ids=folder_ids,
        folder_paths=folder_paths,
        folder_names=folder_names,
        folder_types=folder_types,
        parent_ids=parent_ids,
        folder_path_regex=folder_path_regex,
        has_products=has_products,
        has_tasks=has_tasks,
        has_children=has_children,
        statuses=statuses,
        assignees_all=assignees_all,
        tags=tags,
        active=active,
        has_links=has_links,
        filters=filters,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_folder_by_id(
    project_name: str,
    folder_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[FolderDict]:
    """Query folder entity by id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        folder_id (str): Folder id.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[FolderDict]: Folder entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_folder_by_id(
        project_name=project_name,
        folder_id=folder_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_folder_by_path(
    project_name: str,
    folder_path: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[FolderDict]:
    """Query folder entity by path.

    Folder path is a path to folder with all parent names joined by slash.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        folder_path (str): Folder path.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[FolderDict]: Folder entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_folder_by_path(
        project_name=project_name,
        folder_path=folder_path,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_folder_by_name(
    project_name: str,
    folder_name: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[FolderDict]:
    """Query folder entity by path.

    Warnings:
        Folder name is not a unique identifier of a folder. Function is
            kept for OpenPype 3 compatibility.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        folder_name (str): Folder name.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[FolderDict]: Folder entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_folder_by_name(
        project_name=project_name,
        folder_name=folder_name,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_folder_ids_with_products(
    project_name: str,
    folder_ids: Optional[Iterable[str]] = None,
) -> set[str]:
    """Find folders which have at least one product.

    Folders that have at least one product should be immutable, so they
    should not change path -> change of name or name of any parent
    is not possible.

    Args:
        project_name (str): Name of project.
        folder_ids (Optional[Iterable[str]]): Limit folder ids filtering
            to a set of folders. If set to None all folders on project are
            checked.

    Returns:
        set[str]: Folder ids that have at least one product.

    """
    con = get_server_api_connection()
    return con.get_folder_ids_with_products(
        project_name=project_name,
        folder_ids=folder_ids,
    )


def search_folders(
    project_name: str,
    search: Optional[str] = None,
    folder_search: Optional[str] = None,
    folder_filter: Optional[AdvancedFilterDict] = None,
    task_search: Optional[str] = None,
    task_filter: Optional[AdvancedFilterDict] = None,
) -> list[str]:
    """Search folders using text search and filters.

    Returns ids of folders matching the folder conditions, or containing
        tasks matching the task conditions.

    Args:
        project_name (str): Project name.
        search (Optional[str]): Fulltext search applied to both
            folders and tasks.
        folder_search (Optional[str]): Fulltext search applied
            to folder name, label and path.
        folder_filter (Optional[AdvancedFilterDict]): Filter applied
            to folders.
        task_search (Optional[str]): Fulltext search applied to task
            name, label, type and folder path of the task.
        task_filter (Optional[AdvancedFilterDict]): Filter applied
            to tasks.

    Returns:
        list[str]: Matching folder ids.

    Raises:
        UnsupportedServerVersion: 'search' is used with server version
            lower than 1.15.4.

    """
    con = get_server_api_connection()
    return con.search_folders(
        project_name=project_name,
        search=search,
        folder_search=folder_search,
        folder_filter=folder_filter,
        task_search=task_search,
        task_filter=task_filter,
    )


def get_entity_groups(
    project_name: str,
    entity_type: str,
    grouping_key: str,
    empty: bool = False,
) -> dict[str, Any]:
    """Get groups of entities based on grouping key.

    Example output::

        {
            "groups": [
                {"value": "john.doe", "count": 42, ...},
                ...
            ],
            "key": "assignees",
            "entityType": "task"
        }

    Args:
        project_name (str): Project name.
        entity_type (str): Entity type, e.g. 'folder' or 'task'.
        grouping_key (str): Grouping key, e.g. 'status', 'tags',
            'taskType', 'folderType', 'productType', 'productBaseType',
            'assignees' (tasks only) or 'attrib.{attribute name}'.
        empty (bool): Include empty groups.

    Returns:
        dict[str, Any]: Entity groups data.

    """
    con = get_server_api_connection()
    return con.get_entity_groups(
        project_name=project_name,
        entity_type=entity_type,
        grouping_key=grouping_key,
        empty=empty,
    )


def create_folder(
    project_name: str,
    name: str,
    folder_type: Optional[str] = None,
    parent_id: Optional[str] = None,
    label: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = None,
    folder_id: Optional[str] = None,
) -> str:
    """Create new folder.

    Args:
        project_name (str): Project name.
        name (str): Folder name.
        folder_type (Optional[str]): Folder type.
        parent_id (Optional[str]): Parent folder id. Parent is project
            if is ``None``.
        label (Optional[str]): Label of folder.
        attrib (Optional[dict[str, Any]]): Folder attributes.
        data (Optional[dict[str, Any]]): Folder data.
        tags (Optional[Iterable[str]]): Folder tags.
        status (Optional[str]): Folder status.
        active (Optional[bool]): Folder active state.
        thumbnail_id (Optional[str]): Folder thumbnail id.
        folder_id (Optional[str]): Folder id. If not passed new id is
            generated.

    Returns:
        str: Entity id.

    """
    con = get_server_api_connection()
    return con.create_folder(
        project_name=project_name,
        name=name,
        folder_type=folder_type,
        parent_id=parent_id,
        label=label,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
        folder_id=folder_id,
    )


def update_folder(
    project_name: str,
    folder_id: str,
    name: Optional[str] = None,
    folder_type: Optional[str] = None,
    parent_id: Optional[str] = NOT_SET,
    label: Optional[str] = NOT_SET,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = NOT_SET,
) -> None:
    """Update folder entity on server.

    Do not pass ``parent_id``, ``label`` amd ``thumbnail_id`` if you don't
        want to change their values. Value ``None`` would unset
        their value.

    Update of ``data`` will override existing value on folder entity.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        folder_id (str): Folder id.
        name (Optional[str]): New name.
        folder_type (Optional[str]): New folder type.
        parent_id (Optional[str]): New parent folder id.
        label (Optional[str]): New label.
        attrib (Optional[dict[str, Any]]): New attributes.
        data (Optional[dict[str, Any]]): New data.
        tags (Optional[Iterable[str]]): New tags.
        status (Optional[str]): New status.
        active (Optional[bool]): New active state.
        thumbnail_id (Optional[str]): New thumbnail id.

    """
    con = get_server_api_connection()
    return con.update_folder(
        project_name=project_name,
        folder_id=folder_id,
        name=name,
        folder_type=folder_type,
        parent_id=parent_id,
        label=label,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
    )


def delete_folder(
    project_name: str,
    folder_id: str,
    force: bool = False,
) -> None:
    """Delete folder.

    Args:
        project_name (str): Project name.
        folder_id (str): Folder id to delete.
        force (Optional[bool]): Folder delete folder with all children
            folder, products, versions and representations.

    """
    con = get_server_api_connection()
    return con.delete_folder(
        project_name=project_name,
        folder_id=folder_id,
        force=force,
    )


def get_rest_task(
    project_name: str,
    task_id: str,
) -> Optional[TaskDict]:
    con = get_server_api_connection()
    return con.get_rest_task(
        project_name=project_name,
        task_id=task_id,
    )


def get_tasks(
    project_name: str,
    task_ids: Optional[Iterable[str]] = None,
    task_names: Optional[Iterable[str]] = None,
    task_types: Optional[Iterable[str]] = None,
    folder_ids: Optional[Iterable[str]] = None,
    assignees: Optional[Iterable[str]] = None,
    assignees_all: Optional[Iterable[str]] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Generator[TaskDict, None, None]:
    """Query task entities from server.

    Args:
        project_name (str): Name of project.
        task_ids (Iterable[str]): Task ids to filter.
        task_names (Iterable[str]): Task names used for filtering.
        task_types (Iterable[str]): Task types used for filtering.
        folder_ids (Iterable[str]): Ids of task parents. Use 'None'
            if folder is direct child of project.
        assignees (Optional[Iterable[str]]): Task assignees used for
            filtering. All tasks with any of passed assignees are
            returned.
        assignees_all (Optional[Iterable[str]]): Task assignees used
            for filtering. Task must have all of passed assignees to be
            returned.
        statuses (Optional[Iterable[str]]): Task statuses used for
            filtering.
        tags (Optional[Iterable[str]]): Task tags used for
            filtering.
        active (Optional[bool]): Filter active/inactive tasks.
            Both are returned if is set to None.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
        fields (Optional[Iterable[str]]): Fields to be queried for
            folder. All possible folder fields are returned
            if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Generator[TaskDict, None, None]: Queried task entities.

    """
    con = get_server_api_connection()
    return con.get_tasks(
        project_name=project_name,
        task_ids=task_ids,
        task_names=task_names,
        task_types=task_types,
        folder_ids=folder_ids,
        assignees=assignees,
        assignees_all=assignees_all,
        statuses=statuses,
        tags=tags,
        active=active,
        filters=filters,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_task_by_name(
    project_name: str,
    folder_id: str,
    task_name: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[TaskDict]:
    """Query task entity by name and folder id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        folder_id (str): Folder id.
        task_name (str): Task name
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[TaskDict]: Task entity data or None if was not found.

    """
    con = get_server_api_connection()
    return con.get_task_by_name(
        project_name=project_name,
        folder_id=folder_id,
        task_name=task_name,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_task_by_id(
    project_name: str,
    task_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[TaskDict]:
    """Query task entity by id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        task_id (str): Task id.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[TaskDict]: Task entity data or None if was not found.

    """
    con = get_server_api_connection()
    return con.get_task_by_id(
        project_name=project_name,
        task_id=task_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_tasks_by_folder_paths(
    project_name: str,
    folder_paths: Iterable[str],
    task_names: Optional[Iterable[str]] = None,
    task_types: Optional[Iterable[str]] = None,
    assignees: Optional[Iterable[str]] = None,
    assignees_all: Optional[Iterable[str]] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> dict[str, list[TaskDict]]:
    """Query task entities from server by folder paths.

    Args:
        project_name (str): Name of project.
        folder_paths (list[str]): Folder paths.
        task_names (Iterable[str]): Task names used for filtering.
        task_types (Iterable[str]): Task types used for filtering.
        assignees (Optional[Iterable[str]]): Task assignees used for
            filtering. All tasks with any of passed assignees are
            returned.
        assignees_all (Optional[Iterable[str]]): Task assignees used
            for filtering. Task must have all of passed assignees to be
            returned.
        statuses (Optional[Iterable[str]]): Task statuses used for
            filtering.
        tags (Optional[Iterable[str]]): Task tags used for
            filtering.
        active (Optional[bool]): Filter active/inactive tasks.
            Both are returned if is set to None.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
        fields (Optional[Iterable[str]]): Fields to be queried for
            folder. All possible folder fields are returned
            if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        dict[str, list[TaskDict]]: Task entities by
            folder path.

    """
    con = get_server_api_connection()
    return con.get_tasks_by_folder_paths(
        project_name=project_name,
        folder_paths=folder_paths,
        task_names=task_names,
        task_types=task_types,
        assignees=assignees,
        assignees_all=assignees_all,
        statuses=statuses,
        tags=tags,
        active=active,
        filters=filters,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_tasks_by_folder_path(
    project_name: str,
    folder_path: str,
    task_names: Optional[Iterable[str]] = None,
    task_types: Optional[Iterable[str]] = None,
    assignees: Optional[Iterable[str]] = None,
    assignees_all: Optional[Iterable[str]] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> list[TaskDict]:
    """Query task entities from server by folder path.

    Args:
        project_name (str): Name of project.
        folder_path (str): Folder path.
        task_names (Iterable[str]): Task names used for filtering.
        task_types (Iterable[str]): Task types used for filtering.
        assignees (Optional[Iterable[str]]): Task assignees used for
            filtering. All tasks with any of passed assignees are
            returned.
        assignees_all (Optional[Iterable[str]]): Task assignees used
            for filtering. Task must have all of passed assignees to be
            returned.
        statuses (Optional[Iterable[str]]): Task statuses used for
            filtering.
        tags (Optional[Iterable[str]]): Task tags used for
            filtering.
        active (Optional[bool]): Filter active/inactive tasks.
            Both are returned if is set to None.
        fields (Optional[Iterable[str]]): Fields to be queried for
            folder. All possible folder fields are returned
            if 'None' is passed.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    """
    con = get_server_api_connection()
    return con.get_tasks_by_folder_path(
        project_name=project_name,
        folder_path=folder_path,
        task_names=task_names,
        task_types=task_types,
        assignees=assignees,
        assignees_all=assignees_all,
        statuses=statuses,
        tags=tags,
        active=active,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_task_by_folder_path(
    project_name: str,
    folder_path: str,
    task_name: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes: bool = False,
) -> Optional[TaskDict]:
    """Query task entity by folder path and task name.

    Args:
        project_name (str): Project name.
        folder_path (str): Folder path.
        task_name (str): Task name.
        fields (Optional[Iterable[str]]): Task fields that should
            be returned.
        own_attributes (bool): Fill 'own_attributes' with
            attribute values that are explicitly set on entity, other
            attributes have 'None' value.

    Returns:
        Optional[TaskDict]: Task entity data or None if was not found.

    """
    con = get_server_api_connection()
    return con.get_task_by_folder_path(
        project_name=project_name,
        folder_path=folder_path,
        task_name=task_name,
        fields=fields,
        own_attributes=own_attributes,
    )


def create_task(
    project_name: str,
    name: str,
    task_type: str,
    folder_id: str,
    label: Optional[str] = None,
    assignees: Optional[Iterable[str]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = None,
    task_id: Optional[str] = None,
) -> str:
    """Create new task.

    Args:
        project_name (str): Project name.
        name (str): Folder name.
        task_type (str): Task type.
        folder_id (str): Parent folder id.
        label (Optional[str]): Label of folder.
        assignees (Optional[Iterable[str]]): Task assignees.
        attrib (Optional[dict[str, Any]]): Task attributes.
        data (Optional[dict[str, Any]]): Task data.
        tags (Optional[Iterable[str]]): Task tags.
        status (Optional[str]): Task status.
        active (Optional[bool]): Task active state.
        thumbnail_id (Optional[str]): Task thumbnail id.
        task_id (Optional[str]): Task id. If not passed new id is
            generated.

    Returns:
        str: Task id.

    """
    con = get_server_api_connection()
    return con.create_task(
        project_name=project_name,
        name=name,
        task_type=task_type,
        folder_id=folder_id,
        label=label,
        assignees=assignees,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
        task_id=task_id,
    )


def update_task(
    project_name: str,
    task_id: str,
    name: Optional[str] = None,
    task_type: Optional[str] = None,
    folder_id: Optional[str] = None,
    label: Optional[str] = NOT_SET,
    assignees: Optional[list[str]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = NOT_SET,
) -> None:
    """Update task entity on server.

    Do not pass ``label`` amd ``thumbnail_id`` if you don't
        want to change their values. Value ``None`` would unset
        their value.

    Update of ``data`` will override existing value on folder entity.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        task_id (str): Task id.
        name (Optional[str]): New name.
        task_type (Optional[str]): New task type.
        folder_id (Optional[str]): New folder id.
        label (Optional[Optional[str]]): New label.
        assignees (Optional[str]): New assignees.
        attrib (Optional[dict[str, Any]]): New attributes.
        data (Optional[dict[str, Any]]): New data.
        tags (Optional[Iterable[str]]): New tags.
        status (Optional[str]): New status.
        active (Optional[bool]): New active state.
        thumbnail_id (Optional[str]): New thumbnail id.

    """
    con = get_server_api_connection()
    return con.update_task(
        project_name=project_name,
        task_id=task_id,
        name=name,
        task_type=task_type,
        folder_id=folder_id,
        label=label,
        assignees=assignees,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
    )


def delete_task(
    project_name: str,
    task_id: str,
) -> None:
    """Delete task.

    Args:
        project_name (str): Project name.
        task_id (str): Task id to delete.

    """
    con = get_server_api_connection()
    return con.delete_task(
        project_name=project_name,
        task_id=task_id,
    )


def assign_users_to_task(
    project_name: str,
    task_id: str,
    users: Iterable[str],
    mode: Literal["add", "remove", "set"] = 'add',
) -> None:
    """Change users assigned to a task.

    Notes:
        Users without manager role can only assign or unassign
            themselves.

    Args:
        project_name (str): Project name.
        task_id (str): Task id.
        users (Iterable[str]): User names.
        mode (Literal["add", "remove", "set"]): How passed users are
            applied. 'add' adds users to current assignees, 'remove'
            removes them and 'set' replaces assignees with passed users.

    """
    con = get_server_api_connection()
    return con.assign_users_to_task(
        project_name=project_name,
        task_id=task_id,
        users=users,
        mode=mode,
    )


def get_rest_product(
    project_name: str,
    product_id: str,
) -> Optional[ProductDict]:
    con = get_server_api_connection()
    return con.get_rest_product(
        project_name=project_name,
        product_id=product_id,
    )


def get_products(
    project_name: str,
    product_ids: Optional[Iterable[str]] = None,
    product_names: Optional[Iterable[str]] = None,
    folder_ids: Optional[Iterable[str]] = None,
    product_types: Optional[Iterable[str]] = None,
    product_base_types: Optional[Iterable[str]] = None,
    product_name_regex: Optional[str] = None,
    product_path_regex: Optional[str] = None,
    names_by_folder_ids: Optional[dict[str, Iterable[str]]] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Generator[ProductDict, None, None]:
    """Query products from server.

    Todos:
        Separate 'name_by_folder_ids' filtering to separated method. It
            cannot be combined with some other filters.

    Args:
        project_name (str): Name of project.
        product_ids (Optional[Iterable[str]]): Task ids to filter.
        product_names (Optional[Iterable[str]]): Task names used for
            filtering.
        folder_ids (Optional[Iterable[str]]): Ids of task parents.
            Use 'None' if folder is direct child of project.
        product_types (Optional[Iterable[str]]): Product types used for
            filtering.
        product_base_types (Optional[Iterable[str]]): Product base types
            used for filtering.
        product_name_regex (Optional[str]): Filter products by name regex.
        product_path_regex (Optional[str]): Filter products by path regex.
            Path starts with folder path and ends with product name.
        names_by_folder_ids (Optional[dict[str, Iterable[str]]]): Product
            name filtering by folder id.
        statuses (Optional[Iterable[str]]): Product statuses used
            for filtering.
        tags (Optional[Iterable[str]]): Product tags used
            for filtering.
        active (Optional[bool]): Filter active/inactive products.
            Both are returned if is set to None.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
        fields (Optional[Iterable[str]]): Fields to be queried for
            folder. All possible folder fields are returned
            if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            products.

    Returns:
        Generator[ProductDict, None, None]: Queried product entities.

    """
    con = get_server_api_connection()
    return con.get_products(
        project_name=project_name,
        product_ids=product_ids,
        product_names=product_names,
        folder_ids=folder_ids,
        product_types=product_types,
        product_base_types=product_base_types,
        product_name_regex=product_name_regex,
        product_path_regex=product_path_regex,
        names_by_folder_ids=names_by_folder_ids,
        statuses=statuses,
        tags=tags,
        active=active,
        filters=filters,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_product_by_id(
    project_name: str,
    product_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[ProductDict]:
    """Query product entity by id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        product_id (str): Product id.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            products.

    Returns:
        Optional[ProductDict]: Product entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_product_by_id(
        project_name=project_name,
        product_id=product_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_product_by_name(
    project_name: str,
    product_name: str,
    folder_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[ProductDict]:
    """Query product entity by name and folder id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        product_name (str): Product name.
        folder_id (str): Folder id (Folder is a parent of products).
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            products.

    Returns:
        Optional[ProductDict]: Product entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_product_by_name(
        project_name=project_name,
        product_name=product_name,
        folder_id=folder_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_product_types(
    fields: Optional[Iterable[str]] = None,
) -> list[ProductTypeDict]:
    """Types of products.

    This is server wide information. Product types have 'name', 'icon' and
        'color'.

    Args:
        fields (Optional[Iterable[str]]): Product types fields to query.

    Returns:
        list[ProductTypeDict]: Product types information.

    """
    con = get_server_api_connection()
    return con.get_product_types(
        fields=fields,
    )


def get_project_product_types(
    project_name: str,
    fields: Optional[Iterable[str]] = None,
) -> list[ProductTypeDict]:
    """DEPRECATED Types of products available in a project.

    Filter only product types available in a project.

    Args:
        project_name (str): Name of the project where to look for
            product types.
        fields (Optional[Iterable[str]]): Product types fields to query.

    Returns:
        list[ProductTypeDict]: Product types information.

    """
    con = get_server_api_connection()
    return con.get_project_product_types(
        project_name=project_name,
        fields=fields,
    )


def get_product_type_names(
    project_name: Optional[str] = None,
    product_ids: Optional[Iterable[str]] = None,
) -> set[str]:
    """DEPRECATED Product type names.

    Warnings:
        This function will be probably removed. Matters if 'products_id'
            filter has real use-case.

    Args:
        project_name (Optional[str]): Name of project where to look for
            queried entities.
        product_ids (Optional[Iterable[str]]): Product ids filter. Can be
            used only with 'project_name'.

    Returns:
        set[str]: Product type names.

    """
    con = get_server_api_connection()
    return con.get_product_type_names(
        project_name=project_name,
        product_ids=product_ids,
    )


def create_product(
    project_name: str,
    name: str,
    product_type: str,
    folder_id: str,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    product_base_type: Optional[str] = None,
    product_id: Optional[str] = None,
) -> str:
    """Create new product.

    Args:
        project_name (str): Project name.
        name (str): Product name.
        product_type (str): Product type.
        folder_id (str): Parent folder id.
        attrib (Optional[dict[str, Any]]): Product attributes.
        data (Optional[dict[str, Any]]): Product data.
        tags (Optional[Iterable[str]]): Product tags.
        status (Optional[str]): Product status.
        active (Optional[bool]): Product active state.
        product_base_type (Optional[str]): Product base type.
        product_id (Optional[str]): Product id. If not passed new id is
            generated.

    Returns:
        str: Product id.

    """
    con = get_server_api_connection()
    return con.create_product(
        project_name=project_name,
        name=name,
        product_type=product_type,
        folder_id=folder_id,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        product_base_type=product_base_type,
        product_id=product_id,
    )


def update_product(
    project_name: str,
    product_id: str,
    name: Optional[str] = None,
    folder_id: Optional[str] = None,
    product_type: Optional[str] = None,
    product_base_type: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
) -> None:
    """Update product entity on server.

    Update of ``data`` will override existing value on folder entity.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        product_id (str): Product id.
        name (Optional[str]): New product name.
        folder_id (Optional[str]): New product id.
        product_type (Optional[str]): New product type.
        product_base_type (Optional[str]): New product base type.
        attrib (Optional[dict[str, Any]]): New product attributes.
        data (Optional[dict[str, Any]]): New product data.
        tags (Optional[Iterable[str]]): New product tags.
        status (Optional[str]): New product status.
        active (Optional[bool]): New product active state.

    """
    con = get_server_api_connection()
    return con.update_product(
        project_name=project_name,
        product_id=product_id,
        name=name,
        folder_id=folder_id,
        product_type=product_type,
        product_base_type=product_base_type,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
    )


def delete_product(
    project_name: str,
    product_id: str,
) -> None:
    """Delete product.

    Args:
        project_name (str): Project name.
        product_id (str): Product id to delete.

    """
    con = get_server_api_connection()
    return con.delete_product(
        project_name=project_name,
        product_id=product_id,
    )


def get_rest_version(
    project_name: str,
    version_id: str,
) -> Optional[VersionDict]:
    con = get_server_api_connection()
    return con.get_rest_version(
        project_name=project_name,
        version_id=version_id,
    )


def get_versions(
    project_name: str,
    version_ids: Optional[Iterable[str]] = None,
    product_ids: Optional[Iterable[str]] = None,
    task_ids: Optional[Iterable[str]] = None,
    versions: Optional[Iterable[str]] = None,
    hero: bool = True,
    standard: bool = True,
    latest: Optional[bool] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Generator[VersionDict, None, None]:
    """Get version entities based on passed filters from server.

    Args:
        project_name (str): Name of project where to look for versions.
        version_ids (Optional[Iterable[str]]): Version ids used for
            version filtering.
        product_ids (Optional[Iterable[str]]): Product ids used for
            version filtering.
        task_ids (Optional[Iterable[str]]): Task ids used for
            version filtering.
        versions (Optional[Iterable[int]]): Versions we're interested in.
        hero (Optional[bool]): Skip hero versions when set to False.
        standard (Optional[bool]): Skip standard (non-hero) when
            set to False.
        latest (Optional[bool]): Return only latest version of standard
            versions. This can be combined only with 'standard' attribute
            set to True. When 'active' is set, the latest version
            with that active state is returned, e.g. the latest active
            version when the newest version is inactive.
        statuses (Optional[Iterable[str]]): Representation statuses used
            for filtering.
        tags (Optional[Iterable[str]]): Representation tags used
            for filtering.
        active (Optional[bool]): Receive active/inactive entities.
            Both are returned when 'None' is passed.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
        fields (Optional[Iterable[str]]): Fields to be queried
            for version. All possible folder fields are returned
            if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Generator[VersionDict, None, None]: Queried version entities.

    """
    con = get_server_api_connection()
    return con.get_versions(
        project_name=project_name,
        version_ids=version_ids,
        product_ids=product_ids,
        task_ids=task_ids,
        versions=versions,
        hero=hero,
        standard=standard,
        latest=latest,
        statuses=statuses,
        tags=tags,
        active=active,
        filters=filters,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_version_by_id(
    project_name: str,
    version_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[VersionDict]:
    """Query version entity by id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        version_id (str): Version id.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Optional[VersionDict]: Version entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_version_by_id(
        project_name=project_name,
        version_id=version_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_version_by_name(
    project_name: str,
    version: int,
    product_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[VersionDict]:
    """Query version entity by version and product id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        version (int): Version of version entity.
        product_id (str): Product id. Product is a parent of version.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Optional[VersionDict]: Version entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_version_by_name(
        project_name=project_name,
        version=version,
        product_id=product_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_hero_version_by_id(
    project_name: str,
    version_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[VersionDict]:
    """Query hero version entity by id.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        version_id (int): Hero version id.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Optional[VersionDict]: Version entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_hero_version_by_id(
        project_name=project_name,
        version_id=version_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_hero_version_by_product_id(
    project_name: str,
    product_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[VersionDict]:
    """Query hero version entity by product id.

    Only one hero version is available on a product.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        product_id (int): Product id.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Optional[VersionDict]: Version entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_hero_version_by_product_id(
        project_name=project_name,
        product_id=product_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_hero_versions(
    project_name: str,
    product_ids: Optional[Iterable[str]] = None,
    version_ids: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Generator[VersionDict, None, None]:
    """Query hero versions by multiple filters.

    Only one hero version is available on a product.

    Args:
        project_name (str): Name of project where to look for queried
            entities.
        product_ids (Optional[Iterable[str]]): Product ids.
        version_ids (Optional[Iterable[str]]): Version ids.
        active (Optional[bool]): Receive active/inactive entities.
            Both are returned when 'None' is passed.
        fields (Optional[Iterable[str]]): Fields that should be returned.
            All fields are returned if 'None' is passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Optional[VersionDict]: Version entity data or None
            if was not found.

    """
    con = get_server_api_connection()
    return con.get_hero_versions(
        project_name=project_name,
        product_ids=product_ids,
        version_ids=version_ids,
        active=active,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_last_versions(
    project_name: str,
    product_ids: Iterable[str],
    active: Optional[bool] = True,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> dict[str, Optional[VersionDict]]:
    """Query last version entities by product ids.

    Args:
        project_name (str): Project where to look for representation.
        product_ids (Iterable[str]): Product ids.
        active (Optional[bool]): Receive active/inactive entities.
            Both are returned when 'None' is passed.
        fields (Optional[Iterable[str]]): fields to be queried
            for representations.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        dict[str, Optional[VersionDict]]: Last versions by product id.

    """
    con = get_server_api_connection()
    return con.get_last_versions(
        project_name=project_name,
        product_ids=product_ids,
        active=active,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_last_version_by_product_id(
    project_name: str,
    product_id: str,
    active: Optional[bool] = True,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[VersionDict]:
    """Query last version entity by product id.

    Args:
        project_name (str): Project where to look for representation.
        product_id (str): Product id.
        active (Optional[bool]): Receive active/inactive entities.
            Both are returned when 'None' is passed.
        fields (Optional[Iterable[str]]): fields to be queried
            for representations.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            versions.

    Returns:
        Optional[VersionDict]: Queried version entity or None.

    """
    con = get_server_api_connection()
    return con.get_last_version_by_product_id(
        project_name=project_name,
        product_id=product_id,
        active=active,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_last_version_by_product_name(
    project_name: str,
    product_name: str,
    folder_id: str,
    active: Optional[bool] = True,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[VersionDict]:
    """Query last version entity by product name and folder id.

    Args:
        project_name (str): Project where to look for representation.
        product_name (str): Product name.
        folder_id (str): Folder id.
        active (Optional[bool]): Receive active/inactive entities.
            Both are returned when 'None' is passed.
        fields (Optional[Iterable[str]]): fields to be queried
            for representations.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            representations.

    Returns:
        Optional[VersionDict]: Queried version entity or None.

    """
    con = get_server_api_connection()
    return con.get_last_version_by_product_name(
        project_name=project_name,
        product_name=product_name,
        folder_id=folder_id,
        active=active,
        fields=fields,
        own_attributes=own_attributes,
    )


def version_is_latest(
    project_name: str,
    version_id: str,
) -> bool:
    """Is version latest from a product.

    Args:
        project_name (str): Project where to look for representation.
        version_id (str): Version id.

    Returns:
        bool: Version is latest or not.

    """
    con = get_server_api_connection()
    return con.version_is_latest(
        project_name=project_name,
        version_id=version_id,
    )


def create_version(
    project_name: str,
    version: int,
    product_id: str,
    task_id: Optional[str] = None,
    author: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = None,
    version_id: Optional[str] = None,
) -> str:
    """Create new version.

    Args:
        project_name (str): Project name.
        version (int): Version.
        product_id (str): Parent product id.
        task_id (Optional[str]): Parent task id.
        author (Optional[str]): Version author.
        attrib (Optional[dict[str, Any]]): Version attributes.
        data (Optional[dict[str, Any]]): Version data.
        tags (Optional[Iterable[str]]): Version tags.
        status (Optional[str]): Version status.
        active (Optional[bool]): Version active state.
        thumbnail_id (Optional[str]): Version thumbnail id.
        version_id (Optional[str]): Version id. If not passed new id is
            generated.

    Returns:
        str: Version id.

    """
    con = get_server_api_connection()
    return con.create_version(
        project_name=project_name,
        version=version,
        product_id=product_id,
        task_id=task_id,
        author=author,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
        version_id=version_id,
    )


def update_version(
    project_name: str,
    version_id: str,
    version: Optional[int] = None,
    product_id: Optional[str] = None,
    task_id: Optional[str] = NOT_SET,
    author: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = NOT_SET,
) -> None:
    """Update version entity on server.

    Do not pass ``task_id`` amd ``thumbnail_id`` if you don't
        want to change their values. Value ``None`` would unset
        their value.

    Update of ``data`` will override existing value on folder entity.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        version_id (str): Version id.
        version (Optional[int]): New version.
        product_id (Optional[str]): New product id.
        task_id (Optional[str]): New task id.
        author (Optional[str]): New author username.
        attrib (Optional[dict[str, Any]]): New attributes.
        data (Optional[dict[str, Any]]): New data.
        tags (Optional[Iterable[str]]): New tags.
        status (Optional[str]): New status.
        active (Optional[bool]): New active state.
        thumbnail_id (Optional[str]): New thumbnail id.

    """
    con = get_server_api_connection()
    return con.update_version(
        project_name=project_name,
        version_id=version_id,
        version=version,
        product_id=product_id,
        task_id=task_id,
        author=author,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
    )


def delete_version(
    project_name: str,
    version_id: str,
) -> None:
    """Delete version.

    Args:
        project_name (str): Project name.
        version_id (str): Version id to delete.

    """
    con = get_server_api_connection()
    return con.delete_version(
        project_name=project_name,
        version_id=version_id,
    )


def get_rest_representation(
    project_name: str,
    representation_id: str,
) -> Optional[RepresentationDict]:
    con = get_server_api_connection()
    return con.get_rest_representation(
        project_name=project_name,
        representation_id=representation_id,
    )


def get_representations(
    project_name: str,
    representation_ids: Optional[Iterable[str]] = None,
    representation_names: Optional[Iterable[str]] = None,
    version_ids: Optional[Iterable[str]] = None,
    names_by_version_ids: Optional[dict[str, Iterable[str]]] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    active: Optional[bool] = True,
    has_links: Optional[str] = None,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Generator[RepresentationDict, None, None]:
    """Get representation entities based on passed filters from server.

    .. todo::

        Add separated function for 'names_by_version_ids' filtering.
        Because can't be combined with others.

    Args:
        project_name (str): Name of project where to look for versions.
        representation_ids (Optional[Iterable[str]]): Representation ids
            used for representation filtering.
        representation_names (Optional[Iterable[str]]): Representation
            names used for representation filtering.
        version_ids (Optional[Iterable[str]]): Version ids used for
            representation filtering. Versions are parents of
            representations.
        names_by_version_ids (Optional[dict[str, Iterable[str]]]): Find
            representations by names and version ids. This filter
            discards all other filters.
        statuses (Optional[Iterable[str]]): Representation statuses used
            for filtering.
        tags (Optional[Iterable[str]]): Representation tags used
            for filtering.
        active (Optional[bool]): Receive active/inactive entities.
            Both are returned when 'None' is passed.
        has_links (Optional[Literal[IN, OUT, ANY]]): Filter
            representations with IN/OUT/ANY links.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            representations.

    Returns:
        Generator[RepresentationDict, None, None]: Queried
            representation entities.

    """
    con = get_server_api_connection()
    return con.get_representations(
        project_name=project_name,
        representation_ids=representation_ids,
        representation_names=representation_names,
        version_ids=version_ids,
        names_by_version_ids=names_by_version_ids,
        statuses=statuses,
        tags=tags,
        active=active,
        has_links=has_links,
        filters=filters,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_representation_by_id(
    project_name: str,
    representation_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[RepresentationDict]:
    """Query representation entity from server based on id filter.

    Args:
        project_name (str): Project where to look for representation.
        representation_id (str): Id of representation.
        fields (Optional[Iterable[str]]): fields to be queried
            for representations.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            representations.

    Returns:
        Optional[RepresentationDict]: Queried representation
            entity or None.

    """
    con = get_server_api_connection()
    return con.get_representation_by_id(
        project_name=project_name,
        representation_id=representation_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_representation_by_name(
    project_name: str,
    representation_name: str,
    version_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[RepresentationDict]:
    """Query representation entity by name and version id.

    Args:
        project_name (str): Project where to look for representation.
        representation_name (str): Representation name.
        version_id (str): Version id.
        fields (Optional[Iterable[str]]): fields to be queried
            for representations.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            representations.

    Returns:
        Optional[RepresentationDict]: Queried representation entity
            or None.

    """
    con = get_server_api_connection()
    return con.get_representation_by_name(
        project_name=project_name,
        representation_name=representation_name,
        version_id=version_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_representations_hierarchy(
    project_name: str,
    representation_ids: Iterable[str],
    project_fields: Optional[Iterable[str]] = None,
    folder_fields: Optional[Iterable[str]] = None,
    task_fields: Optional[Iterable[str]] = None,
    product_fields: Optional[Iterable[str]] = None,
    version_fields: Optional[Iterable[str]] = None,
    representation_fields: Optional[Iterable[str]] = None,
) -> dict[str, RepresentationHierarchy]:
    """Find representation with parents by representation id.

    Representation entity with parent entities up to project.

    Default fields are used when any fields are set to `None`. But it is
        possible to pass in empty iterable (list, set, tuple) to skip
        entity.

    Args:
        project_name (str): Project where to look for entities.
        representation_ids (Iterable[str]): Representation ids.
        project_fields (Optional[Iterable[str]]): Project fields.
        folder_fields (Optional[Iterable[str]]): Folder fields.
        task_fields (Optional[Iterable[str]]): Task fields.
        product_fields (Optional[Iterable[str]]): Product fields.
        version_fields (Optional[Iterable[str]]): Version fields.
        representation_fields (Optional[Iterable[str]]): Representation
            fields.

    Returns:
        dict[str, RepresentationHierarchy]: Parent entities by
            representation id.

    """
    con = get_server_api_connection()
    return con.get_representations_hierarchy(
        project_name=project_name,
        representation_ids=representation_ids,
        project_fields=project_fields,
        folder_fields=folder_fields,
        task_fields=task_fields,
        product_fields=product_fields,
        version_fields=version_fields,
        representation_fields=representation_fields,
    )


def get_representation_hierarchy(
    project_name: str,
    representation_id: str,
    project_fields: Optional[Iterable[str]] = None,
    folder_fields: Optional[Iterable[str]] = None,
    task_fields: Optional[Iterable[str]] = None,
    product_fields: Optional[Iterable[str]] = None,
    version_fields: Optional[Iterable[str]] = None,
    representation_fields: Optional[Iterable[str]] = None,
) -> Optional[RepresentationHierarchy]:
    """Find representation parents by representation id.

    Representation parent entities up to project.

    Args:
        project_name (str): Project where to look for entities.
        representation_id (str): Representation id.
        project_fields (Optional[Iterable[str]]): Project fields.
        folder_fields (Optional[Iterable[str]]): Folder fields.
        task_fields (Optional[Iterable[str]]): Task fields.
        product_fields (Optional[Iterable[str]]): Product fields.
        version_fields (Optional[Iterable[str]]): Version fields.
        representation_fields (Optional[Iterable[str]]): Representation
            fields.

    Returns:
        RepresentationHierarchy: Representation hierarchy entities.

    """
    con = get_server_api_connection()
    return con.get_representation_hierarchy(
        project_name=project_name,
        representation_id=representation_id,
        project_fields=project_fields,
        folder_fields=folder_fields,
        task_fields=task_fields,
        product_fields=product_fields,
        version_fields=version_fields,
        representation_fields=representation_fields,
    )


def get_representations_parents(
    project_name: str,
    representation_ids: Iterable[str],
    project_fields: Optional[Iterable[str]] = None,
    folder_fields: Optional[Iterable[str]] = None,
    product_fields: Optional[Iterable[str]] = None,
    version_fields: Optional[Iterable[str]] = None,
) -> dict[str, RepresentationParents]:
    """Find representations parents by representation id.

    Representation parent entities up to project.

    Args:
        project_name (str): Project where to look for entities.
        representation_ids (Iterable[str]): Representation ids.
        project_fields (Optional[Iterable[str]]): Project fields.
        folder_fields (Optional[Iterable[str]]): Folder fields.
        product_fields (Optional[Iterable[str]]): Product fields.
        version_fields (Optional[Iterable[str]]): Version fields.

    Returns:
        dict[str, RepresentationParents]: Parent entities by
            representation id.

    """
    con = get_server_api_connection()
    return con.get_representations_parents(
        project_name=project_name,
        representation_ids=representation_ids,
        project_fields=project_fields,
        folder_fields=folder_fields,
        product_fields=product_fields,
        version_fields=version_fields,
    )


def get_representation_parents(
    project_name: str,
    representation_id: str,
    project_fields: Optional[Iterable[str]] = None,
    folder_fields: Optional[Iterable[str]] = None,
    product_fields: Optional[Iterable[str]] = None,
    version_fields: Optional[Iterable[str]] = None,
) -> Optional[RepresentationParents]:
    """Find representation parents by representation id.

    Representation parent entities up to project.

    Args:
        project_name (str): Project where to look for entities.
        representation_id (str): Representation id.
        project_fields (Optional[Iterable[str]]): Project fields.
        folder_fields (Optional[Iterable[str]]): Folder fields.
        product_fields (Optional[Iterable[str]]): Product fields.
        version_fields (Optional[Iterable[str]]): Version fields.

    Returns:
        RepresentationParents: Representation parent entities.

    """
    con = get_server_api_connection()
    return con.get_representation_parents(
        project_name=project_name,
        representation_id=representation_id,
        project_fields=project_fields,
        folder_fields=folder_fields,
        product_fields=product_fields,
        version_fields=version_fields,
    )


def get_repre_ids_by_context_filters(
    project_name: str,
    context_filters: Optional[dict[str, Iterable[str]]],
    representation_names: Optional[Iterable[str]] = None,
    version_ids: Optional[Iterable[str]] = None,
) -> list[str]:
    """Find representation ids which match passed context filters.

    Each representation has context integrated on representation entity in
    database. The context may contain project, folder, task name or
    product name, product type and many more. This implementation gives
    option to quickly filter representation based on representation data
    in database.

    Context filters have defined structure. To define filter of nested
        subfield use dot '.' as delimiter (For example 'task.name').
    Filter values can be regex filters. String or ``re.Pattern`` can
        be used.

    Args:
        project_name (str): Project where to look for representations.
        context_filters (dict[str, list[str]]): Filters of context fields.
        representation_names (Optional[Iterable[str]]): Representation
            names, can be used as additional filter for representations
            by their names.
        version_ids (Optional[Iterable[str]]): Version ids, can be used
            as additional filter for representations by their parent ids.

    Returns:
        list[str]: Representation ids that match passed filters.

    Example:
        The function returns just representation ids so if entities are
            required for funtionality they must be queried afterwards by
            their ids.
        >>> from ayon_api import get_repre_ids_by_context_filters
        >>> from ayon_api import get_representations
        >>> project_name = "testProject"
        >>> filters = {
        ...     "task.name": ["[aA]nimation"],
        ...     "product": [".*[Mm]ain"]
        ... }
        >>> repre_ids = get_repre_ids_by_context_filters(
        ...     project_name, filters)
        >>> repres = get_representations(project_name, repre_ids)

    """
    con = get_server_api_connection()
    return con.get_repre_ids_by_context_filters(
        project_name=project_name,
        context_filters=context_filters,
        representation_names=representation_names,
        version_ids=version_ids,
    )


def create_representation(
    project_name: str,
    name: str,
    version_id: str,
    files: Optional[list[dict[str, Any]]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    traits: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    representation_id: Optional[str] = None,
) -> str:
    """Create new representation.

    Args:
        project_name (str): Project name.
        name (str): Representation name.
        version_id (str): Parent version id.
        files (Optional[list[dict]]): Representation files information.
        attrib (Optional[dict[str, Any]]): Representation attributes.
        data (Optional[dict[str, Any]]): Representation data.
        traits (Optional[dict[str, Any]]): Representation traits
            serialized data as dict.
        tags (Optional[Iterable[str]]): Representation tags.
        status (Optional[str]): Representation status.
        active (Optional[bool]): Representation active state.
        representation_id (Optional[str]): Representation id. If not
            passed new id is generated.

    Returns:
        str: Representation id.

    """
    con = get_server_api_connection()
    return con.create_representation(
        project_name=project_name,
        name=name,
        version_id=version_id,
        files=files,
        attrib=attrib,
        data=data,
        traits=traits,
        tags=tags,
        status=status,
        active=active,
        representation_id=representation_id,
    )


def update_representation(
    project_name: str,
    representation_id: str,
    name: Optional[str] = None,
    version_id: Optional[str] = None,
    files: Optional[list[dict[str, Any]]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    traits: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
) -> None:
    """Update representation entity on server.

    Update of ``data`` will override existing value on folder entity.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        representation_id (str): Representation id.
        name (Optional[str]): New name.
        version_id (Optional[str]): New version id.
        files (Optional[list[dict]]): New files
            information.
        attrib (Optional[dict[str, Any]]): New attributes.
        data (Optional[dict[str, Any]]): New data.
        traits (Optional[dict[str, Any]]): New traits.
        tags (Optional[Iterable[str]]): New tags.
        status (Optional[str]): New status.
        active (Optional[bool]): New active state.

    """
    con = get_server_api_connection()
    return con.update_representation(
        project_name=project_name,
        representation_id=representation_id,
        name=name,
        version_id=version_id,
        files=files,
        attrib=attrib,
        data=data,
        traits=traits,
        tags=tags,
        status=status,
        active=active,
    )


def delete_representation(
    project_name: str,
    representation_id: str,
) -> None:
    """Delete representation.

    Args:
        project_name (str): Project name.
        representation_id (str): Representation id to delete.

    """
    con = get_server_api_connection()
    return con.delete_representation(
        project_name=project_name,
        representation_id=representation_id,
    )


def get_workfile_entities(
    project_name: str,
    *,
    workfile_ids: Optional[Iterable[str]] = None,
    task_ids: Optional[Iterable[str]] = None,
    paths: Optional[Iterable[str]] = None,
    path_regex: Optional[str] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    has_links: Optional[str] = None,
    fields: Optional[Iterable[str]] = None,
) -> Generator[WorkfileInfoDict, None, None]:
    """Workfile info entities by passed filters.

    Args:
        project_name (str): Project under which the entity is located.
        workfile_ids (Optional[Iterable[str]]): Workfile ids.
        task_ids (Optional[Iterable[str]]): Task ids.
        paths (Optional[Iterable[str]]): Rootless workfiles paths.
        path_regex (Optional[str]): Regex filter for workfile path.
        statuses (Optional[Iterable[str]]): Workfile info statuses used
            for filtering.
        tags (Optional[Iterable[str]]): Workfile info tags used
            for filtering.
        has_links (Optional[Literal[IN, OUT, ANY]]): Filter
            representations with IN/OUT/ANY links.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.

    Returns:
        Generator[WorkfileInfoDict, None, None]: Queried workfile info
            entites.

    """
    con = get_server_api_connection()
    return con.get_workfile_entities(
        project_name=project_name,
        workfile_ids=workfile_ids,
        task_ids=task_ids,
        paths=paths,
        path_regex=path_regex,
        statuses=statuses,
        tags=tags,
        has_links=has_links,
        fields=fields,
    )


def get_workfile_entity(
    project_name: str,
    task_id: str,
    path: str,
    *,
    fields: Optional[Iterable[str]] = None,
) -> Optional[WorkfileInfoDict]:
    """Workfile info entity by task id and workfile path.

    Args:
        project_name (str): Project under which the entity is located.
        task_id (str): Task id.
        path (str): Rootless workfile path.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.

    Returns:
        Optional[WorkfileInfoDict]: Workfile info entity or None.

    """
    con = get_server_api_connection()
    return con.get_workfile_entity(
        project_name=project_name,
        task_id=task_id,
        path=path,
        fields=fields,
    )


def get_workfile_entity_by_id(
    project_name: str,
    workfile_id: str,
    *,
    fields: Optional[Iterable[str]] = None,
) -> Optional[WorkfileInfoDict]:
    """Workfile info entity by id.

    Args:
        project_name (str): Project under which the entity is located.
        workfile_id (str): Workfile info id.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.

    Returns:
        Optional[WorkfileInfoDict]: Workfile info entity or None.

    """
    con = get_server_api_connection()
    return con.get_workfile_entity_by_id(
        project_name=project_name,
        workfile_id=workfile_id,
        fields=fields,
    )


def create_workfile_entity(
    project_name: str,
    path: str,
    task_id: str,
    *,
    thumbnail_id: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    workfile_id: Optional[str] = None,
) -> str:
    """Create new workfile.

    Args:
        project_name (str): Project name.
        path (str): Representation name.
        task_id (str): Parent task id.
        thumbnail_id (Optional[str]): Thumbnail id.
        attrib (Optional[dict[str, Any]]): Representation attributes.
        data (Optional[dict[str, Any]]): Representation data.
        tags (Optional[Iterable[str]]): Representation tags.
        status (Optional[str]): Representation status.
        active (Optional[bool]): Representation active state.
        workfile_id (Optional[str]): Workfile info id. If not
            passed new id is generated.

    Returns:
        str: Workfile info id.

    """
    con = get_server_api_connection()
    return con.create_workfile_entity(
        project_name=project_name,
        path=path,
        task_id=task_id,
        thumbnail_id=thumbnail_id,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        workfile_id=workfile_id,
    )


def update_workfile_entity(
    project_name: str,
    workfile_id: str,
    *,
    path: Optional[str] = None,
    task_id: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = NOT_SET,
    created_by: Optional[str] = None,
    updated_by: Optional[str] = None,
) -> None:
    """Update workfile entity on server.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        workfile_id (str): Workfile id.
        path (Optional[str]): New rootless workfile path..
        task_id (Optional[str]): New parent task id.
        attrib (Optional[dict[str, Any]]): New attributes.
        data (Optional[dict[str, Any]]): New data.
        tags (Optional[Iterable[str]]): New tags.
        status (Optional[str]): New status.
        active (Optional[bool]): New active state.
        thumbnail_id (Optional[str]): New thumbnail id.
        created_by (Optional[str]): New created by username.
        updated_by (Optional[str]): New updated by username.

    """
    con = get_server_api_connection()
    return con.update_workfile_entity(
        project_name=project_name,
        workfile_id=workfile_id,
        path=path,
        task_id=task_id,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
        created_by=created_by,
        updated_by=updated_by,
    )


def delete_workfile_entity(
    project_name: str,
    workfile_id: str,
) -> None:
    """Delete workfile entity on server.

    Args:
        project_name (str): Project name.
        workfile_id (str): Workfile id to delete.

    """
    con = get_server_api_connection()
    return con.delete_workfile_entity(
        project_name=project_name,
        workfile_id=workfile_id,
    )


def get_workfiles_info(
    project_name: str,
    workfile_ids: Optional[Iterable[str]] = None,
    task_ids: Optional[Iterable[str]] = None,
    paths: Optional[Iterable[str]] = None,
    path_regex: Optional[str] = None,
    statuses: Optional[Iterable[str]] = None,
    tags: Optional[Iterable[str]] = None,
    has_links: Optional[str] = None,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Generator[WorkfileInfoDict, None, None]:
    """DEPRECATED Workfile info entities by passed filters.

    Args:
        project_name (str): Project under which the entity is located.
        workfile_ids (Optional[Iterable[str]]): Workfile ids.
        task_ids (Optional[Iterable[str]]): Task ids.
        paths (Optional[Iterable[str]]): Rootless workfiles paths.
        path_regex (Optional[str]): Regex filter for workfile path.
        statuses (Optional[Iterable[str]]): Workfile info statuses used
            for filtering.
        tags (Optional[Iterable[str]]): Workfile info tags used
            for filtering.
        has_links (Optional[Literal[IN, OUT, ANY]]): Filter
            representations with IN/OUT/ANY links.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            workfiles.

    Returns:
        Generator[WorkfileInfoDict, None, None]: Queried workfile info
            entites.

    """
    con = get_server_api_connection()
    return con.get_workfiles_info(
        project_name=project_name,
        workfile_ids=workfile_ids,
        task_ids=task_ids,
        paths=paths,
        path_regex=path_regex,
        statuses=statuses,
        tags=tags,
        has_links=has_links,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_workfile_info(
    project_name: str,
    task_id: str,
    path: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[WorkfileInfoDict]:
    """DEPRECATED Workfile info entity by task id and workfile path.

    Args:
        project_name (str): Project under which the entity is located.
        task_id (str): Task id.
        path (str): Rootless workfile path.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            workfiles.

    Returns:
        Optional[WorkfileInfoDict]: Workfile info entity or None.

    """
    con = get_server_api_connection()
    return con.get_workfile_info(
        project_name=project_name,
        task_id=task_id,
        path=path,
        fields=fields,
        own_attributes=own_attributes,
    )


def get_workfile_info_by_id(
    project_name: str,
    workfile_id: str,
    fields: Optional[Iterable[str]] = None,
    own_attributes=_PLACEHOLDER,
) -> Optional[WorkfileInfoDict]:
    """DEPRECATED Workfile info entity by id.

    Args:
        project_name (str): Project under which the entity is located.
        workfile_id (str): Workfile info id.
        fields (Optional[Iterable[str]]): Fields to be queried for
            representation. All possible fields are returned if 'None' is
            passed.
        own_attributes (Optional[bool]): DEPRECATED: Not supported for
            workfiles.

    Returns:
        Optional[WorkfileInfoDict]: Workfile info entity or None.

    """
    con = get_server_api_connection()
    return con.get_workfile_info_by_id(
        project_name=project_name,
        workfile_id=workfile_id,
        fields=fields,
        own_attributes=own_attributes,
    )


def update_workfile_info(
    project_name: str,
    workfile_id: str,
    path: Optional[str] = None,
    task_id: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[Iterable[str]] = None,
    status: Optional[str] = None,
    active: Optional[bool] = None,
    thumbnail_id: Optional[str] = NOT_SET,
    created_by: Optional[str] = None,
    updated_by: Optional[str] = None,
) -> None:
    """DEPRECATED Update workfile entity on server.

    Update of ``attrib`` does change only passed attributes. If you want
        to unset value, use ``None``.

    Args:
        project_name (str): Project name.
        workfile_id (str): Workfile id.
        path (Optional[str]): New rootless workfile path..
        task_id (Optional[str]): New parent task id.
        attrib (Optional[dict[str, Any]]): New attributes.
        data (Optional[dict[str, Any]]): New data.
        tags (Optional[Iterable[str]]): New tags.
        status (Optional[str]): New status.
        active (Optional[bool]): New active state.
        thumbnail_id (Optional[str]): New thumbnail id.
        created_by (Optional[str]): New created by username.
        updated_by (Optional[str]): New updated by username.

    """
    con = get_server_api_connection()
    return con.update_workfile_info(
        project_name=project_name,
        workfile_id=workfile_id,
        path=path,
        task_id=task_id,
        attrib=attrib,
        data=data,
        tags=tags,
        status=status,
        active=active,
        thumbnail_id=thumbnail_id,
        created_by=created_by,
        updated_by=updated_by,
    )


def delete_workfile_info(
    project_name: str,
    workfile_id: str,
) -> None:
    """DEPRECATED Delete workfile entity on server.

    Args:
        project_name (str): Project name.
        workfile_id (str): Workfile id to delete.

    """
    con = get_server_api_connection()
    return con.delete_workfile_info(
        project_name=project_name,
        workfile_id=workfile_id,
    )


def get_full_link_type_name(
    link_type_name: str,
    input_type: str,
    output_type: str,
) -> str:
    """Calculate full link type name used for query from server.

    Args:
        link_type_name (str): Type of link.
        input_type (str): Input entity type of link.
        output_type (str): Output entity type of link.

    Returns:
        str: Full name of link type used for query from server.

    """
    con = get_server_api_connection()
    return con.get_full_link_type_name(
        link_type_name=link_type_name,
        input_type=input_type,
        output_type=output_type,
    )


def get_link_types(
    project_name: str,
) -> list[dict[str, Any]]:
    """All link types available on a project.

    Example output:
        [
            {
                "name": "reference|folder|folder",
                "link_type": "reference",
                "input_type": "folder",
                "output_type": "folder",
                "data": {}
            }
        ]

    Args:
        project_name (str): Name of project where to look for link types.

    Returns:
        list[dict[str, Any]]: Link types available on project.

    """
    con = get_server_api_connection()
    return con.get_link_types(
        project_name=project_name,
    )


def get_link_type(
    project_name: str,
    link_type_name: str,
    input_type: str,
    output_type: str,
) -> Optional[dict[str, Any]]:
    """Get link type data.

    There is not dedicated REST endpoint to get single link type,
    so method 'get_link_types' is used.

    Example output:
        {
            "name": "reference|folder|folder",
            "link_type": "reference",
            "input_type": "folder",
            "output_type": "folder",
            "data": {}
        }

    Args:
        project_name (str): Project where link type is available.
        link_type_name (str): Name of link type.
        input_type (str): Input entity type of link.
        output_type (str): Output entity type of link.

    Returns:
        Optional[dict[str, Any]]: Link type information.

    """
    con = get_server_api_connection()
    return con.get_link_type(
        project_name=project_name,
        link_type_name=link_type_name,
        input_type=input_type,
        output_type=output_type,
    )


def create_link_type(
    project_name: str,
    link_type_name: str,
    input_type: str,
    output_type: str,
    data: Optional[dict[str, Any]] = None,
) -> None:
    """Create or update link type on server.

    Warning:
        Because PUT is used for creation it is also used for update.

    Args:
        project_name (str): Project where link type is created.
        link_type_name (str): Name of link type.
        input_type (str): Input entity type of link.
        output_type (str): Output entity type of link.
        data (Optional[dict[str, Any]]): Additional data related to link.

    Raises:
        HTTPRequestError: Server error happened.

    """
    con = get_server_api_connection()
    return con.create_link_type(
        project_name=project_name,
        link_type_name=link_type_name,
        input_type=input_type,
        output_type=output_type,
        data=data,
    )


def delete_link_type(
    project_name: str,
    link_type_name: str,
    input_type: str,
    output_type: str,
) -> None:
    """Remove link type from project.

    Args:
        project_name (str): Project where link type is created.
        link_type_name (str): Name of link type.
        input_type (str): Input entity type of link.
        output_type (str): Output entity type of link.

    Raises:
        HTTPRequestError: Server error happened.

    """
    con = get_server_api_connection()
    return con.delete_link_type(
        project_name=project_name,
        link_type_name=link_type_name,
        input_type=input_type,
        output_type=output_type,
    )


def make_sure_link_type_exists(
    project_name: str,
    link_type_name: str,
    input_type: str,
    output_type: str,
    data: Optional[dict[str, Any]] = None,
) -> None:
    """Make sure link type exists on a project.

    Args:
        project_name (str): Name of project.
        link_type_name (str): Name of link type.
        input_type (str): Input entity type of link.
        output_type (str): Output entity type of link.
        data (Optional[dict[str, Any]]): Link type related data.

    """
    con = get_server_api_connection()
    return con.make_sure_link_type_exists(
        project_name=project_name,
        link_type_name=link_type_name,
        input_type=input_type,
        output_type=output_type,
        data=data,
    )


def create_link(
    project_name: str,
    link_type_name: str,
    input_id: str,
    input_type: str,
    output_id: str,
    output_type: str,
    link_name: Optional[str] = None,
    data: Optional[dict[str, Any]] = None,
) -> CreateLinkResponseData:
    """Create link between 2 entities.

    Link has a type which must already exists on a project.

    Example output::

        {
            "id": "59a212c0d2e211eda0e20242ac120002"
        }

    Args:
        project_name (str): Project where the link is created.
        link_type_name (str): Type of link.
        input_id (str): Input entity id.
        input_type (str): Entity type of input entity.
        output_id (str): Output entity id.
        output_type (str): Entity type of output entity.
        link_name (Optional[str]): Name of link.
        data (Optional[dict[str, Any]]): Additional data to be stored
            with the link.

    Returns:
        CreateLinkResponseData: Information about link.

    Raises:
        HTTPRequestError: Server error happened.

    """
    con = get_server_api_connection()
    return con.create_link(
        project_name=project_name,
        link_type_name=link_type_name,
        input_id=input_id,
        input_type=input_type,
        output_id=output_id,
        output_type=output_type,
        link_name=link_name,
        data=data,
    )


def create_links(
    project_name: str,
    links: list[CreateLinkData],
) -> list[CreateLinksResponseItem]:
    """Create multiple links in a single request.

    Example of link data::
        [
            {
                "input": "59a212c0d2e211eda0e20242ac120001",
                "output": "59a212c0d2e211eda0e20242ac120002",
                "linkType": "reference|folder|folder",
                "name": "my_link",
                "data": {"key": "value"}
            }
        ]

    Args:
        project_name (str): Project where links are created.
        links (list[CreateLinkData]): List of link data.

    Returns:
        list[CreateLinksResponseItem]: Information about created links.

    Raises:
        ValueError: Link data is invalid.

    """
    con = get_server_api_connection()
    return con.create_links(
        project_name=project_name,
        links=links,
    )


def delete_link(
    project_name: str,
    link_id: str,
) -> None:
    """Remove link by id.

    Args:
        project_name (str): Project where link exists.
        link_id (str): Id of link.

    Raises:
        HTTPRequestError: Server error happened.

    """
    con = get_server_api_connection()
    return con.delete_link(
        project_name=project_name,
        link_id=link_id,
    )


def get_entities_links(
    project_name: str,
    entity_type: str,
    entity_ids: Optional[Iterable[str]] = None,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
    link_names: Optional[Iterable[str]] = None,
    link_name_regex: Optional[str] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Helper method to get links from server for entity types.

    .. highlight:: text
    .. code-block:: text

        Example output:
        {
            "59a212c0d2e211eda0e20242ac120001": [
                {
                    "id": "59a212c0d2e211eda0e20242ac120002",
                    "linkType": "reference",
                    "description": "reference link between folders",
                    "projectName": "my_project",
                    "author": "frantadmin",
                    "entityId": "b1df109676db11ed8e8c6c9466b19aa8",
                    "entityType": "folder",
                    "direction": "out"
                },
                ...
            ],
            ...
        }

    Args:
        project_name (str): Project where links are.
        entity_type (Literal["folder", "task", "product",
            "version", "representations"]): Entity type.
        entity_ids (Optional[Iterable[str]]): Ids of entities for which
            links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.
        link_names (Optional[Iterable[str]]): Link name filters.
        link_name_regex (Optional[str]): Regex filter for link name.

    Returns:
        dict[str, list[dict[str, Any]]]: Link info by entity ids.

    """
    con = get_server_api_connection()
    return con.get_entities_links(
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
        link_types=link_types,
        link_direction=link_direction,
        link_names=link_names,
        link_name_regex=link_name_regex,
    )


def get_folders_links(
    project_name: str,
    folder_ids: Optional[Iterable[str]] = None,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Query folders links from server.

    Args:
        project_name (str): Project where links are.
        folder_ids (Optional[Iterable[str]]): Ids of folders for which
            links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        dict[str, list[dict[str, Any]]]: Link info by folder ids.

    """
    con = get_server_api_connection()
    return con.get_folders_links(
        project_name=project_name,
        folder_ids=folder_ids,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_folder_links(
    project_name: str,
    folder_id: str,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> list[dict[str, Any]]:
    """Query folder links from server.

    Args:
        project_name (str): Project where links are.
        folder_id (str): Folder id for which links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        list[dict[str, Any]]: Link info of folder.

    """
    con = get_server_api_connection()
    return con.get_folder_links(
        project_name=project_name,
        folder_id=folder_id,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_tasks_links(
    project_name: str,
    task_ids: Optional[Iterable[str]] = None,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Query tasks links from server.

    Args:
        project_name (str): Project where links are.
        task_ids (Optional[Iterable[str]]): Ids of tasks for which
            links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        dict[str, list[dict[str, Any]]]: Link info by task ids.

    """
    con = get_server_api_connection()
    return con.get_tasks_links(
        project_name=project_name,
        task_ids=task_ids,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_task_links(
    project_name: str,
    task_id: str,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> list[dict[str, Any]]:
    """Query task links from server.

    Args:
        project_name (str): Project where links are.
        task_id (str): Task id for which links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        list[dict[str, Any]]: Link info of task.

    """
    con = get_server_api_connection()
    return con.get_task_links(
        project_name=project_name,
        task_id=task_id,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_products_links(
    project_name: str,
    product_ids: Optional[Iterable[str]] = None,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Query products links from server.

    Args:
        project_name (str): Project where links are.
        product_ids (Optional[Iterable[str]]): Ids of products for which
            links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        dict[str, list[dict[str, Any]]]: Link info by product ids.

    """
    con = get_server_api_connection()
    return con.get_products_links(
        project_name=project_name,
        product_ids=product_ids,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_product_links(
    project_name: str,
    product_id: str,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> list[dict[str, Any]]:
    """Query product links from server.

    Args:
        project_name (str): Project where links are.
        product_id (str): Product id for which links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        list[dict[str, Any]]: Link info of product.

    """
    con = get_server_api_connection()
    return con.get_product_links(
        project_name=project_name,
        product_id=product_id,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_versions_links(
    project_name: str,
    version_ids: Optional[Iterable[str]] = None,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Query versions links from server.

    Args:
        project_name (str): Project where links are.
        version_ids (Optional[Iterable[str]]): Ids of versions for which
            links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        dict[str, list[dict[str, Any]]]: Link info by version ids.

    """
    con = get_server_api_connection()
    return con.get_versions_links(
        project_name=project_name,
        version_ids=version_ids,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_version_links(
    project_name: str,
    version_id: str,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> list[dict[str, Any]]:
    """Query version links from server.

    Args:
        project_name (str): Project where links are.
        version_id (str): Version id for which links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        list[dict[str, Any]]: Link info of version.

    """
    con = get_server_api_connection()
    return con.get_version_links(
        project_name=project_name,
        version_id=version_id,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_representations_links(
    project_name: str,
    representation_ids: Optional[Iterable[str]] = None,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Query representations links from server.

    Args:
        project_name (str): Project where links are.
        representation_ids (Optional[Iterable[str]]): Ids of
            representations for which links should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        dict[str, list[dict[str, Any]]]: Link info by representation ids.

    """
    con = get_server_api_connection()
    return con.get_representations_links(
        project_name=project_name,
        representation_ids=representation_ids,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_representation_links(
    project_name: str,
    representation_id: str,
    link_types: Optional[Iterable[str]] = None,
    link_direction: Optional[LinkDirection] = None,
) -> list[dict[str, Any]]:
    """Query representation links from server.

    Args:
        project_name (str): Project where links are.
        representation_id (str): Representation id for which links
            should be received.
        link_types (Optional[Iterable[str]]): Link type filters.
        link_direction (Optional[Literal["in", "out"]]): Link direction
            filter.

    Returns:
        list[dict[str, Any]]: Link info of representation.

    """
    con = get_server_api_connection()
    return con.get_representation_links(
        project_name=project_name,
        representation_id=representation_id,
        link_types=link_types,
        link_direction=link_direction,
    )


def get_entity_lists(
    project_name: str,
    *,
    list_ids: Optional[Iterable[str]] = None,
    active: Optional[bool] = None,
    filters: Optional[AdvancedFilterDict] = None,
    fields: Optional[Iterable[str]] = None,
) -> Generator[dict[str, Any], None, None]:
    """Fetch entity lists from AYON server.

    Warnings:
        You can't get list items for lists with different 'entityType' in
            one call.

    Notes:
        To get list items, you have to pass 'items' field or
            'items.{sub-fields you want}' to 'fields' argument.

    Args:
        project_name (str): Project name where entity lists are.
        list_ids (Optional[Iterable[str]]): List of entity list ids to
            fetch.
        active (Optional[bool]): Filter by active state of entity lists.
        filters (Optional[AdvancedFilterDict]): Advanced filtering options.
            Requires AYON server 1.8.3 or newer.
        fields (Optional[Iterable[str]]): Fields to fetch from server.

    Returns:
        Generator[dict[str, Any], None, None]: Entity list entities
            matching defined filters.

    """
    con = get_server_api_connection()
    return con.get_entity_lists(
        project_name=project_name,
        list_ids=list_ids,
        active=active,
        filters=filters,
        fields=fields,
    )


def get_entity_list_rest(
    project_name: str,
    list_id: str,
) -> Optional[dict[str, Any]]:
    """Get entity list by id using REST API.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id.

    Returns:
        Optional[dict[str, Any]]: Entity list data or None if not found.

    """
    con = get_server_api_connection()
    return con.get_entity_list_rest(
        project_name=project_name,
        list_id=list_id,
    )


def get_entity_list_by_id(
    project_name: str,
    list_id: str,
    fields: Optional[Iterable[str]] = None,
) -> Optional[dict[str, Any]]:
    """Get entity list by id using GraphQl.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id.
        fields (Optional[Iterable[str]]): Fields to fetch from server.

    Returns:
        Optional[dict[str, Any]]: Entity list data or None if not found.

    """
    con = get_server_api_connection()
    return con.get_entity_list_by_id(
        project_name=project_name,
        list_id=list_id,
        fields=fields,
    )


def create_entity_list(
    project_name: str,
    entity_type: EntityListEntityType,
    label: str,
    *,
    list_type: Optional[str] = None,
    access: Optional[dict[str, Any]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    template: Optional[dict[str, Any]] = None,
    entity_list_folder_id: Optional[str] = None,
    owner: Optional[str] = None,
    active: Optional[bool] = None,
    items: Optional[list[dict[str, Any]]] = None,
    list_id: Optional[str] = None,
) -> str:
    """Create entity list.

    Args:
        project_name (str): Project name where entity list lives.
        entity_type (EntityListEntityType): Which entity types can be
            used in list.
        label (str): Entity list label.
        list_type (Optional[str]): Entity list type.
        access (Optional[dict[str, Any]]): Access control for entity list.
        attrib (Optional[dict[str, Any]]): Attribute values of
            entity list.
        data (Optional[dict[str, Any]]): Custom data of entity list.
        tags (Optional[list[str]]): Entity list tags.
        template (Optional[dict[str, Any]]): Dynamic list template.
        entity_list_folder_id (Optional[str]): Entity list folder id.
        owner (Optional[str]): New owner of the list.
        active (Optional[bool]): Change active state of entity list.
        items (Optional[list[dict[str, Any]]]): Initial items in
            entity list.
        list_id (Optional[str]): Entity list id.

    """
    con = get_server_api_connection()
    return con.create_entity_list(
        project_name=project_name,
        entity_type=entity_type,
        label=label,
        list_type=list_type,
        access=access,
        attrib=attrib,
        data=data,
        tags=tags,
        template=template,
        entity_list_folder_id=entity_list_folder_id,
        owner=owner,
        active=active,
        items=items,
        list_id=list_id,
    )


def update_entity_list(
    project_name: str,
    list_id: str,
    *,
    label: Optional[str] = None,
    access: Optional[dict[str, Any]] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    entity_list_folder_id: str | None | type[NOT_SET] = NOT_SET,
    owner: Optional[str] = None,
    active: Optional[bool] = None,
) -> None:
    """Update entity list.

    Args:
        project_name (str): Project name where entity list lives.
        list_id (str): Entity list id that will be updated.
        label (Optional[str]): New label of entity list.
        access (Optional[dict[str, Any]]): Access control for entity list.
        attrib (Optional[dict[str, Any]]): Attribute values of
            entity list.
        data (Optional[dict[str, Any]]): Custom data of entity list.
        tags (Optional[list[str]]): Entity list tags.
        entity_list_folder_id (str | None | type[NOT_SET]): New entity
            list folder id. Use ``None`` to move entity list to root.
            Use 'NOT_SET' to keep current folder.
        owner (Optional[str]): New owner of the list.
        active (Optional[bool]): Change active state of entity list.

    """
    con = get_server_api_connection()
    return con.update_entity_list(
        project_name=project_name,
        list_id=list_id,
        label=label,
        access=access,
        attrib=attrib,
        data=data,
        tags=tags,
        entity_list_folder_id=entity_list_folder_id,
        owner=owner,
        active=active,
    )


def delete_entity_list(
    project_name: str,
    list_id: str,
) -> None:
    """Delete entity list from project.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id that will be removed.

    """
    con = get_server_api_connection()
    return con.delete_entity_list(
        project_name=project_name,
        list_id=list_id,
    )


def get_entity_list_attribute_definitions(
    project_name: str,
    list_id: str,
) -> list[EntityListAttributeDefinitionDict]:
    """Get attribute definitioins on entity list.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id.

    Returns:
        list[EntityListAttributeDefinitionDict]: List of attribute
            definitions.

    """
    con = get_server_api_connection()
    return con.get_entity_list_attribute_definitions(
        project_name=project_name,
        list_id=list_id,
    )


def set_entity_list_attribute_definitions(
    project_name: str,
    list_id: str,
    attribute_definitions: list[EntityListAttributeDefinitionDict],
) -> None:
    """Set attribute definitioins on entity list.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id.
        attribute_definitions (list[EntityListAttributeDefinitionDict]):
            List of attribute definitions.

    """
    con = get_server_api_connection()
    return con.set_entity_list_attribute_definitions(
        project_name=project_name,
        list_id=list_id,
        attribute_definitions=attribute_definitions,
    )


def create_entity_list_item(
    project_name: str,
    list_id: str,
    entity_id: str,
    *,
    position: Optional[int] = None,
    label: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    item_id: Optional[str] = None,
) -> str:
    """Create entity list item.

    Args:
        project_name (str): Project name where entity list lives.
        list_id (str): Entity list id where item will be added.
        entity_id (str): Id of entity added to the list.
        position (Optional[int]): Position of item in entity list.
        label (Optional[str]): Label of item in entity list.
        attrib (Optional[dict[str, Any]]): Item attribute values.
        data (Optional[dict[str, Any]]): Item data.
        tags (Optional[list[str]]): Tags of item in entity list.
        item_id (Optional[str]): Id of item that will be created.

    Returns:
        str: Item id.

    """
    con = get_server_api_connection()
    return con.create_entity_list_item(
        project_name=project_name,
        list_id=list_id,
        entity_id=entity_id,
        position=position,
        label=label,
        attrib=attrib,
        data=data,
        tags=tags,
        item_id=item_id,
    )


def update_entity_list_items(
    project_name: str,
    list_id: str,
    items: list[dict[str, Any]],
    mode: EntityListItemMode,
) -> None:
    """Update items in entity list.

    Args:
        project_name (str): Project name where entity list live.
        list_id (str): Entity list id.
        items (list[dict[str, Any]]): Entity list items.
        mode (EntityListItemMode): Mode of items update.

    """
    con = get_server_api_connection()
    return con.update_entity_list_items(
        project_name=project_name,
        list_id=list_id,
        items=items,
        mode=mode,
    )


def update_entity_list_item(
    project_name: str,
    list_id: str,
    item_id: str,
    *,
    new_list_id: Optional[str] = None,
    position: Optional[int] = None,
    label: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
) -> None:
    """Update item in entity list.

    Args:
        project_name (str): Project name where entity list live.
        list_id (str): Entity list id where item lives.
        item_id (str): Item id that will be removed from entity list.
        new_list_id (Optional[str]): New entity list id where item will be
            added.
        position (Optional[int]): Position of item in entity list.
        label (Optional[str]): Label of item in entity list.
        attrib (Optional[dict[str, Any]]): Attributes of item in entity
            list.
        data (Optional[dict[str, Any]]): Custom data of item in
            entity list.
        tags (Optional[list[str]]): Tags of item in entity list.

    """
    con = get_server_api_connection()
    return con.update_entity_list_item(
        project_name=project_name,
        list_id=list_id,
        item_id=item_id,
        new_list_id=new_list_id,
        position=position,
        label=label,
        attrib=attrib,
        data=data,
        tags=tags,
    )


def delete_entity_list_item(
    project_name: str,
    list_id: str,
    item_id: str,
) -> None:
    """Delete item from entity list.

    Args:
        project_name (str): Project name where entity list live.
        list_id (str): Entity list id from which item will be removed.
        item_id (str): Item id that will be removed from entity list.

    """
    con = get_server_api_connection()
    return con.delete_entity_list_item(
        project_name=project_name,
        list_id=list_id,
        item_id=item_id,
    )


def get_entity_list_entities(
    project_name: str,
    entity_list_id: str,
) -> dict[str, Any]:
    """Get entity list items using REST API.

    Args:
        project_name (str): Project name.
        entity_list_id (str): Entity list id.

    Returns:
        dict[str, Any]: Information about entities on the list.

    """
    con = get_server_api_connection()
    return con.get_entity_list_entities(
        project_name=project_name,
        entity_list_id=entity_list_id,
    )


def get_entity_list_folders_raw(
    project_name: str,
) -> dict[str, Any]:
    """Get entity list folders.

    Args:
        project_name (str): Project name.

    Returns:
        dict[str, Any]: Raw output of entity list folders output. At this
            moment contains only "folders" key with list of folders,
            but it can be extended in the future.

    """
    con = get_server_api_connection()
    return con.get_entity_list_folders_raw(
        project_name=project_name,
    )


def get_entity_list_folders(
    project_name: str,
) -> list[dict[str, Any]]:
    """Get entity list folders.

    Returns:
        list[dict[str, Any]]: List of entity list folders.

    """
    con = get_server_api_connection()
    return con.get_entity_list_folders(
        project_name=project_name,
    )


def create_entity_list_folder(
    project_name: str,
    label: str,
    *,
    parent_id: str | None = None,
    color: str | None = None,
    icon: str | None = None,
    scope: list[EntityListScope] | None = None,
    data: dict[str, Any] | None = None,
    access: dict[str, Any] | None = None,
    entity_list_folder_id: str | None = None,
) -> str:
    """Create entity list folder.

    Args:
        project_name (str): Project name.
        label (str): Folder label.
        parent_id (str | None): Parent folder id. If None, the folder will
            be created in root.
        color (str | None): Folder color.
        icon (str | None): Folder icon.
        scope (list[EntityListScope] | None): Folder scope. Empty list can
            be used to scope folder for all views.
        data (dict[str, Any] | None): Custom data of entity list folder.
        access (dict[str, Any] | None): Access control for
            entity list folder.
        entity_list_folder_id (str | None): Id of folder that will be
            created. If None, a new id will be generated.

    Returns:
        str: Created entity list folder id.

    """
    con = get_server_api_connection()
    return con.create_entity_list_folder(
        project_name=project_name,
        label=label,
        parent_id=parent_id,
        color=color,
        icon=icon,
        scope=scope,
        data=data,
        access=access,
        entity_list_folder_id=entity_list_folder_id,
    )


def update_entity_list_folder(
    project_name: str,
    entity_list_folder_id: str,
    *,
    label: str | None = None,
    parent_id: str | None | type[NOT_SET] = NOT_SET,
    color: str | None = None,
    icon: str | None = None,
    scope: list[EntityListScope] | None = None,
    data: dict[str, Any] | None = None,
    access: dict[str, Any] | None = None,
) -> None:
    """Update entity list folder.

    Args:
        project_name (str): Project name.
        entity_list_folder_id (str): Folder id that will be updated.
        label (str | None): New label of entity list folder.
        parent_id (str | None | type[NOT_SET]): New parent id of entity
            list folder. If None, the folder will be moved to root.
        color (str | None): New color of entity list folder.
        icon (str | None): New icon of entity list folder.
        scope (list[EntityListScope] | None): New scope of entity list
            folder. Empty list can be used to scope folder for all views.
        data (dict[str, Any] | None): Custom data of entity list folder.
        access (dict[str, Any] | None): Access control for
            entity list folder.

    """
    con = get_server_api_connection()
    return con.update_entity_list_folder(
        project_name=project_name,
        entity_list_folder_id=entity_list_folder_id,
        label=label,
        parent_id=parent_id,
        color=color,
        icon=icon,
        scope=scope,
        data=data,
        access=access,
    )


def delete_entity_list_folder(
    project_name: str,
    entity_list_folder_id: str,
) -> None:
    """Delete entity list folder."""
    con = get_server_api_connection()
    return con.delete_entity_list_folder(
        project_name=project_name,
        entity_list_folder_id=entity_list_folder_id,
    )


def set_entity_list_folders_order(
    project_name: str,
    order: list[str],
) -> None:
    """Change order of entity list folders.

    Args:
        project_name (str): Project name.
        order (list[str]): List of folder ids in desired order.

    """
    con = get_server_api_connection()
    return con.set_entity_list_folders_order(
        project_name=project_name,
        order=order,
    )


def materialize_entity_list(
    project_name: str,
    list_id: str,
) -> dict[str, Any]:
    """Materialize entity list.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id.

    Returns:
        dict[str, Any]: Summary of materialized entity list.

    """
    con = get_server_api_connection()
    return con.materialize_entity_list(
        project_name=project_name,
        list_id=list_id,
    )


def set_entity_list_items_order(
    project_name: str,
    list_id: str,
    order: list[str],
) -> None:
    """Change order of items in entity list.

    Args:
        project_name (str): Project name.
        list_id (str): Entity list id.
        order (list[str]): Item ids in desired order. Must contain
            each item of the entity list exactly once.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.15.9.

    """
    con = get_server_api_connection()
    return con.set_entity_list_items_order(
        project_name=project_name,
        list_id=list_id,
        order=order,
    )


def get_thumbnail_by_id(
    project_name: str,
    thumbnail_id: str,
) -> ThumbnailContent:
    """Get thumbnail from server by id.

    Warnings:
        Please keep in mind that used endpoint is allowed only for admins
            and managers. Use 'get_thumbnail' with entity type and id
            to allow access for artists.

    Notes:
        It is recommended to use one of prepared entity type specific
            methods 'get_folder_thumbnail', 'get_version_thumbnail' or
            'get_workfile_thumbnail'.
        We do recommend pass thumbnail id if you have access to it. Each
            entity that allows thumbnails has 'thumbnailId' field, so it
            can be queried.

    Args:
        project_name (str): Project under which the entity is located.
        thumbnail_id (Optional[str]): DEPRECATED Use
            'get_thumbnail_by_id'.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    """
    con = get_server_api_connection()
    return con.get_thumbnail_by_id(
        project_name=project_name,
        thumbnail_id=thumbnail_id,
    )


def get_thumbnail(
    project_name: str,
    entity_type: str,
    entity_id: str,
    thumbnail_id: Optional[str] = None,
) -> ThumbnailContent:
    """Get thumbnail from server.

    Permissions of thumbnails are related to entities so thumbnails must
    be queried per entity. So an entity type and entity id is required
    to be passed.

    Notes:
        It is recommended to use one of prepared entity type specific
            methods 'get_folder_thumbnail', 'get_version_thumbnail' or
            'get_workfile_thumbnail'.
        We do recommend pass thumbnail id if you have access to it. Each
            entity that allows thumbnails has 'thumbnailId' field, so it
            can be queried.

    Args:
        project_name (str): Project under which the entity is located.
        entity_type (str): Entity type which passed entity id represents.
        entity_id (str): Entity id for which thumbnail should be returned.
        thumbnail_id (Optional[str]): DEPRECATED Use
            'get_thumbnail_by_id'.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    """
    con = get_server_api_connection()
    return con.get_thumbnail(
        project_name=project_name,
        entity_type=entity_type,
        entity_id=entity_id,
        thumbnail_id=thumbnail_id,
    )


def get_folder_thumbnail(
    project_name: str,
    folder_id: str,
    thumbnail_id: Optional[str] = None,
) -> ThumbnailContent:
    """Prepared method to receive thumbnail for folder entity.

    Args:
        project_name (str): Project under which the entity is located.
        folder_id (str): Folder id for which thumbnail should be returned.
        thumbnail_id (Optional[str]): Prepared thumbnail id from entity.
            Used only to check if thumbnail was already cached.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    """
    con = get_server_api_connection()
    return con.get_folder_thumbnail(
        project_name=project_name,
        folder_id=folder_id,
        thumbnail_id=thumbnail_id,
    )


def get_task_thumbnail(
    project_name: str,
    task_id: str,
) -> ThumbnailContent:
    """Prepared method to receive thumbnail for task entity.

    Args:
        project_name (str): Project under which the entity is located.
        task_id (str): Folder id for which thumbnail should be returned.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    """
    con = get_server_api_connection()
    return con.get_task_thumbnail(
        project_name=project_name,
        task_id=task_id,
    )


def get_version_thumbnail(
    project_name: str,
    version_id: str,
    thumbnail_id: Optional[str] = None,
) -> ThumbnailContent:
    """Prepared method to receive thumbnail for version entity.

    Args:
        project_name (str): Project under which the entity is located.
        version_id (str): Version id for which thumbnail should be
            returned.
        thumbnail_id (Optional[str]): Prepared thumbnail id from entity.
            Used only to check if thumbnail was already cached.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    """
    con = get_server_api_connection()
    return con.get_version_thumbnail(
        project_name=project_name,
        version_id=version_id,
        thumbnail_id=thumbnail_id,
    )


def get_workfile_thumbnail(
    project_name: str,
    workfile_id: str,
    thumbnail_id: Optional[str] = None,
) -> ThumbnailContent:
    """Prepared method to receive thumbnail for workfile entity.

    Args:
        project_name (str): Project under which the entity is located.
        workfile_id (str): Worfile id for which thumbnail should be
            returned.
        thumbnail_id (Optional[str]): Prepared thumbnail id from entity.
            Used only to check if thumbnail was already cached.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    """
    con = get_server_api_connection()
    return con.get_workfile_thumbnail(
        project_name=project_name,
        workfile_id=workfile_id,
        thumbnail_id=thumbnail_id,
    )


def create_thumbnail(
    project_name: str,
    src_filepath: str,
    thumbnail_id: Optional[str] = None,
) -> str:
    """Create new thumbnail on server from passed path.

    Args:
        project_name (str): Project where the thumbnail will be created
            and can be used.
        src_filepath (str): Filepath to thumbnail which should be uploaded.
        thumbnail_id (Optional[str]): Prepared if of thumbnail.

    Returns:
        str: Created thumbnail id.

    Raises:
        ValueError: When thumbnail source cannot be processed.

    """
    con = get_server_api_connection()
    return con.create_thumbnail(
        project_name=project_name,
        src_filepath=src_filepath,
        thumbnail_id=thumbnail_id,
    )


def create_thumbnail_with_stream(
    project_name: str,
    stream: StreamType,
    thumbnail_id: Optional[str] = None,
) -> str:
    """Create new thumbnail on server from byte stream.

    Args:
        project_name (str): Project where the thumbnail will be created
            and can be used.
        stream (StreamType): Thumbnail content stream.
        thumbnail_id (Optional[str]): Prepared if of thumbnail.

    Returns:
        str: Created thumbnail id.

    Raises:
        ValueError: When a thumbnail source cannot be processed.

    """
    con = get_server_api_connection()
    return con.create_thumbnail_with_stream(
        project_name=project_name,
        stream=stream,
        thumbnail_id=thumbnail_id,
    )


def update_thumbnail(
    project_name: str,
    thumbnail_id: str,
    src_filepath: str,
) -> None:
    """Change thumbnail content by id.

    Update can be also used to create new thumbnail.

    Args:
        project_name (str): Project where the thumbnail will be created
            and can be used.
        thumbnail_id (str): Thumbnail id to update.
        src_filepath (str): Filepath to thumbnail which should be uploaded.

    Raises:
        ValueError: When thumbnail source cannot be processed.

    """
    con = get_server_api_connection()
    return con.update_thumbnail(
        project_name=project_name,
        thumbnail_id=thumbnail_id,
        src_filepath=src_filepath,
    )


def update_thumbnail_from_stream(
    project_name: str,
    thumbnail_id: str,
    stream: StreamType,
) -> None:
    """Change thumbnail content by id.

    Update can be also used to create new thumbnail.

    Args:
        project_name (str): Project where the thumbnail will be created
            and can be used.
        thumbnail_id (str): Thumbnail id to update.
        stream (StreamType): Thumbnail content stream.

    """
    con = get_server_api_connection()
    return con.update_thumbnail_from_stream(
        project_name=project_name,
        thumbnail_id=thumbnail_id,
        stream=stream,
    )


def set_entity_thumbnail(
    project_name: str,
    entity_type: str,
    entity_id: str,
    src_filepath: str,
) -> str:
    """Upload new thumbnail for an entity.

    Created thumbnail is automatically set on the entity.

    Args:
        project_name (str): Project under which the entity is located.
        entity_type (str): Entity type. Supported types are 'folder',
            'task', 'version' and 'workfile'.
        entity_id (str): Entity id.
        src_filepath (str): Filepath to thumbnail which should be uploaded.

    Returns:
        str: Created thumbnail id.

    Raises:
        ValueError: When thumbnail source cannot be processed.

    """
    con = get_server_api_connection()
    return con.set_entity_thumbnail(
        project_name=project_name,
        entity_type=entity_type,
        entity_id=entity_id,
        src_filepath=src_filepath,
    )


def set_entity_thumbnail_from_stream(
    project_name: str,
    entity_type: str,
    entity_id: str,
    stream: StreamType,
) -> str:
    """Upload new thumbnail for an entity from byte stream.

    Created thumbnail is automatically set on the entity.

    Args:
        project_name (str): Project under which the entity is located.
        entity_type (str): Entity type. Supported types are 'folder',
            'task', 'version' and 'workfile'.
        entity_id (str): Entity id.
        stream (StreamType): Thumbnail content stream.

    Returns:
        str: Created thumbnail id.

    """
    con = get_server_api_connection()
    return con.set_entity_thumbnail_from_stream(
        project_name=project_name,
        entity_type=entity_type,
        entity_id=entity_id,
        stream=stream,
    )


def get_project_thumbnail(
    project_name: str,
) -> ThumbnailContent:
    """Get project thumbnail.

    Args:
        project_name (str): Project name.

    Returns:
        ThumbnailContent: Thumbnail content wrapper. Does not have to be
            valid.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.15.0.

    """
    con = get_server_api_connection()
    return con.get_project_thumbnail(
        project_name=project_name,
    )


def set_project_thumbnail(
    project_name: str,
    src_filepath: str,
) -> str:
    """Upload project thumbnail.

    Args:
        project_name (str): Project name.
        src_filepath (str): Filepath to thumbnail which should be uploaded.

    Returns:
        str: Thumbnail id of project thumbnail.

    Raises:
        ValueError: When thumbnail source cannot be processed.
        UnsupportedServerVersion: Server version is lower than 1.15.0.

    """
    con = get_server_api_connection()
    return con.set_project_thumbnail(
        project_name=project_name,
        src_filepath=src_filepath,
    )


def set_project_thumbnail_from_stream(
    project_name: str,
    stream: StreamType,
) -> str:
    """Upload project thumbnail from byte stream.

    Args:
        project_name (str): Project name.
        stream (StreamType): Thumbnail content stream.

    Returns:
        str: Thumbnail id of project thumbnail.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.15.0.

    """
    con = get_server_api_connection()
    return con.set_project_thumbnail_from_stream(
        project_name=project_name,
        stream=stream,
    )


def create_user(
    user_name: str,
    *,
    password: Optional[str] = None,
    api_key: Optional[str] = None,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    active: Optional[bool] = None,
) -> None:
    """Create new user.

    User level and access is defined in 'data', e.g. 'isAdmin',
        'isManager', 'isService', 'isGuest', 'accessGroups'
        ({project_name: [access_group_name, ...]}) or
        'defaultAccessGroups' ([access_group_name, ...]).

    Args:
        user_name (str): Name of the user.
        password (Optional[str]): Password of the user. Service users
            cannot have password.
        api_key (Optional[str]): Api key for a service user.
        attrib (Optional[dict[str, Any]]): User attributes.
        data (Optional[dict[str, Any]]): User data.
        active (Optional[bool]): User active state.

    """
    con = get_server_api_connection()
    return con.create_user(
        user_name=user_name,
        password=password,
        api_key=api_key,
        attrib=attrib,
        data=data,
        active=active,
    )


def update_user(
    user_name: str,
    *,
    attrib: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    active: Optional[bool] = None,
) -> None:
    """Update user.

    Non-manager users can change only their own attributes.

    Args:
        user_name (str): Name of the user.
        attrib (Optional[dict[str, Any]]): User attributes to change.
        data (Optional[dict[str, Any]]): User data to change.
        active (Optional[bool]): User active state.

    """
    con = get_server_api_connection()
    return con.update_user(
        user_name=user_name,
        attrib=attrib,
        data=data,
        active=active,
    )


def delete_user(
    user_name: str,
) -> None:
    """Delete user.

    Args:
        user_name (str): Name of the user.

    """
    con = get_server_api_connection()
    return con.delete_user(
        user_name=user_name,
    )


def rename_user(
    user_name: str,
    new_user_name: str,
) -> None:
    """Rename user.

    This is a manager-only operation. Target user name must not exist.

    Args:
        user_name (str): Current name of the user.
        new_user_name (str): New name of the user.

    """
    con = get_server_api_connection()
    return con.rename_user(
        user_name=user_name,
        new_user_name=new_user_name,
    )


def change_password(
    user_name: str,
    *,
    password: Optional[str] = None,
    api_key: Optional[str] = None,
) -> None:
    """Change user password or service user api key.

    Only one of 'password' or 'api_key' should be passed. If both are
        passed the password is changed.

    Args:
        user_name (str): Name of the user.
        password (Optional[str]): New password.
        api_key (Optional[str]): New api key of a service user. Must be
            32 characters long hex string.

    """
    con = get_server_api_connection()
    return con.change_password(
        user_name=user_name,
        password=password,
        api_key=api_key,
    )


def set_user_access_groups(
    user_name: str,
    access_groups: dict[str, list[str]],
) -> None:
    """Set user access groups on projects.

    Projects that are not in 'access_groups' are not affected. Pass
        an empty list to remove access to a project.

    Args:
        user_name (str): Name of the user.
        access_groups (dict[str, list[str]]): Access groups by
            project name.

    """
    con = get_server_api_connection()
    return con.set_user_access_groups(
        user_name=user_name,
        access_groups=access_groups,
    )


def get_user_sessions(
    user_name: str,
) -> list[dict[str, Any]]:
    """Get active sessions of user.

    Args:
        user_name (str): Name of the user.

    Returns:
        list[dict[str, Any]]: Sessions with 'token', 'isService',
            'lastUsed' and 'clientInfo' keys.

    """
    con = get_server_api_connection()
    return con.get_user_sessions(
        user_name=user_name,
    )


def delete_user_session(
    user_name: str,
    session_id: str,
) -> None:
    """Delete user session (logout).

    Args:
        user_name (str): Name of the user.
        session_id (str): Session id (token).

    """
    con = get_server_api_connection()
    return con.delete_user_session(
        user_name=user_name,
        session_id=session_id,
    )


def get_user_api_keys(
    user_name: str,
) -> list[dict[str, Any]]:
    """Get api keys of user.

    Args:
        user_name (str): Name of the user.

    Returns:
        list[dict[str, Any]]: Api keys with 'id', 'label', 'preview',
            'created' and 'expires' keys.

    """
    con = get_server_api_connection()
    return con.get_user_api_keys(
        user_name=user_name,
    )


def create_user_api_key(
    user_name: str,
    label: str,
    key: str,
    *,
    expires: Optional[float] = None,
) -> None:
    """Create api key for user.

    Args:
        user_name (str): Name of the user.
        label (str): Label of the api key. Must be unique for the user.
        key (str): The api key value.
        expires (Optional[float]): Expiration timestamp.

    """
    con = get_server_api_connection()
    return con.create_user_api_key(
        user_name=user_name,
        label=label,
        key=key,
        expires=expires,
    )


def update_user_api_key(
    user_name: str,
    api_key_id: str,
    *,
    label: Optional[str] = None,
    expires: Optional[float] = None,
) -> None:
    """Update api key of user.

    Args:
        user_name (str): Name of the user.
        api_key_id (str): Api key id.
        label (Optional[str]): New label of the api key.
        expires (Optional[float]): New expiration timestamp.

    """
    con = get_server_api_connection()
    return con.update_user_api_key(
        user_name=user_name,
        api_key_id=api_key_id,
        label=label,
        expires=expires,
    )


def delete_user_api_key(
    user_name: str,
    api_key_id: str,
) -> None:
    """Delete api key of user.

    Args:
        user_name (str): Name of the user.
        api_key_id (str): Api key id.

    """
    con = get_server_api_connection()
    return con.delete_user_api_key(
        user_name=user_name,
        api_key_id=api_key_id,
    )


def get_user_permissions(
    user_name: Optional[str] = None,
    project_name: Optional[str] = None,
) -> dict[str, Any]:
    """Get user permissions.

    Without 'user_name' are returned permissions of current user. For
        current user without 'project_name' is returned user level with
        studio and per-project permissions. Otherwise, are returned
        studio permissions, or project permissions if 'project_name'
        is passed.

    Args:
        user_name (Optional[str]): Name of the user. Current user is used
            if not passed.
        project_name (Optional[str]): Project name.

    Returns:
        dict[str, Any]: User permissions.

    """
    con = get_server_api_connection()
    return con.get_user_permissions(
        user_name=user_name,
        project_name=project_name,
    )


def get_access_groups(
    project_name: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Get access groups.

    Args:
        project_name (Optional[str]): Project name. Studio level access
            groups are returned if not passed.

    Returns:
        list[dict[str, Any]]: Access groups with 'name' and
            'isProjectLevel' keys.

    """
    con = get_server_api_connection()
    return con.get_access_groups(
        project_name=project_name,
    )


def get_access_group_schema(
    project_name: Optional[str] = None,
) -> dict[str, Any]:
    """Get access group (permissions) settings schema.

    Args:
        project_name (Optional[str]): Project name used as context.

    Returns:
        dict[str, Any]: Access group schema.

    """
    con = get_server_api_connection()
    return con.get_access_group_schema(
        project_name=project_name,
    )


def get_access_group(
    access_group_name: str,
    project_name: Optional[str] = None,
) -> dict[str, Any]:
    """Get access group definition (permissions).

    Args:
        access_group_name (str): Access group name.
        project_name (Optional[str]): Project name. Studio level access
            group is returned if not passed.

    Returns:
        dict[str, Any]: Access group permissions.

    """
    con = get_server_api_connection()
    return con.get_access_group(
        access_group_name=access_group_name,
        project_name=project_name,
    )


def save_access_group(
    access_group_name: str,
    permissions: dict[str, Any],
    project_name: Optional[str] = None,
) -> None:
    """Create or update access group.

    Args:
        access_group_name (str): Access group name.
        permissions (dict[str, Any]): Access group permissions.
        project_name (Optional[str]): Project name. Studio level access
            group is saved if not passed.

    """
    con = get_server_api_connection()
    return con.save_access_group(
        access_group_name=access_group_name,
        permissions=permissions,
        project_name=project_name,
    )


def delete_access_group(
    access_group_name: str,
    project_name: Optional[str] = None,
) -> None:
    """Delete access group.

    Args:
        access_group_name (str): Access group name.
        project_name (Optional[str]): Project name. Studio level access
            group is deleted if not passed.

    """
    con = get_server_api_connection()
    return con.delete_access_group(
        access_group_name=access_group_name,
        project_name=project_name,
    )


def set_projects_access(
    access: dict[str, dict[str, list[str]]],
) -> None:
    """Set access of multiple users to multiple projects.

    Projects not present in the payload are not affected. Pass an empty
        list to revoke access to a project.

    Example::

        {
            "alice": {
                "MyProject01": ["editor"],
                "MyProject02": ["artist"],
            },
            "bob": {
                "MyProject01": ["artist", "reviewer"],
                "MyProject02": [],
            },
        }

    Args:
        access (dict[str, dict[str, list[str]]]): Access groups by
            project name by user name.

    """
    con = get_server_api_connection()
    return con.set_projects_access(
        access=access,
    )


def get_teams(
    project_name: str,
    *,
    show_members: bool = False,
) -> list[dict[str, Any]]:
    """Get teams in a project.

    Args:
        project_name (str): Project name.
        show_members (bool): Include team members in the response.

    Returns:
        list[dict[str, Any]]: Teams with 'name', 'memberCount',
            'leaders' and optionally 'members' keys.

    """
    con = get_server_api_connection()
    return con.get_teams(
        project_name=project_name,
        show_members=show_members,
    )


def update_teams(
    project_name: str,
    teams: list[dict[str, Any]],
) -> None:
    """Create or replace multiple teams in a project.

    Teams that are not in 'teams' are not affected.

    Args:
        project_name (str): Project name.
        teams (list[dict[str, Any]]): Teams with 'name' and 'members'
            keys. Member is a dictionary with 'name', 'leader'
            and 'roles' keys.

    """
    con = get_server_api_connection()
    return con.update_teams(
        project_name=project_name,
        teams=teams,
    )


def save_team(
    project_name: str,
    team_name: str,
    members: list[dict[str, Any]],
) -> None:
    """Create or replace a team in a project.

    Args:
        project_name (str): Project name.
        team_name (str): Team name.
        members (list[dict[str, Any]]): Team members. Member is
            a dictionary with 'name', 'leader' and 'roles' keys.

    """
    con = get_server_api_connection()
    return con.save_team(
        project_name=project_name,
        team_name=team_name,
        members=members,
    )


def delete_team(
    project_name: str,
    team_name: str,
) -> None:
    """Delete a team from a project.

    Args:
        project_name (str): Project name.
        team_name (str): Team name.

    """
    con = get_server_api_connection()
    return con.delete_team(
        project_name=project_name,
        team_name=team_name,
    )


def save_team_member(
    project_name: str,
    team_name: str,
    member_name: str,
    *,
    leader: bool = False,
    roles: Optional[list[str]] = None,
) -> None:
    """Add or replace a team member.

    Args:
        project_name (str): Project name.
        team_name (str): Team name.
        member_name (str): User name.
        leader (bool): Is user a leader of the team.
        roles (Optional[list[str]]): User roles in the team.

    """
    con = get_server_api_connection()
    return con.save_team_member(
        project_name=project_name,
        team_name=team_name,
        member_name=member_name,
        leader=leader,
        roles=roles,
    )


def delete_team_member(
    project_name: str,
    team_name: str,
    member_name: str,
) -> None:
    """Remove a member from a team.

    Args:
        project_name (str): Project name.
        team_name (str): Team name.
        member_name (str): User name.

    """
    con = get_server_api_connection()
    return con.delete_team_member(
        project_name=project_name,
        team_name=team_name,
        member_name=member_name,
    )


def get_project_users(
    project_name: str,
) -> dict[str, list[str]]:
    """Get users with explicitly set access groups on a project.

    Managers and admins are not included as they have access to all
        projects.

    Args:
        project_name (str): Project name.

    Returns:
        dict[str, list[str]]: Access groups by user name.

    """
    con = get_server_api_connection()
    return con.get_project_users(
        project_name=project_name,
    )


def set_project_user_access_groups(
    project_name: str,
    user_name: str,
    access_groups: list[str],
) -> dict[str, list[str]]:
    """Set access groups of a user on a project.

    Pass an empty list to remove user access to the project.

    Args:
        project_name (str): Project name.
        user_name (str): User name.
        access_groups (list[str]): Access group names.

    Returns:
        dict[str, list[str]]: Access groups by user name of all users
            on the project.

    """
    con = get_server_api_connection()
    return con.set_project_user_access_groups(
        project_name=project_name,
        user_name=user_name,
        access_groups=access_groups,
    )


def get_services() -> list[dict[str, Any]]:
    """Get addon services registered on server.

    Only administrators receive the services, other users get an
        empty list.

    Returns:
        list[dict[str, Any]]: List of services.

    """
    con = get_server_api_connection()
    return con.get_services()


def spawn_service(
    service_name: str,
    addon_name: str,
    addon_version: str,
    service: str,
    hostname: str,
    config: Optional[dict[str, Any]] = None,
) -> None:
    """Spawn (create) a new addon service.

    Requires administrator privileges.

    Args:
        service_name (str): Unique name of the service.
        addon_name (str): Name of addon that provides the service.
        addon_version (str): Version of addon.
        service (str): Name of service defined by the addon.
        hostname (str): Name of host (ASH) where service should run.
        config (Optional[dict[str, Any]]): Service configuration
            e.g. 'volumes', 'ports', 'memLimit', 'user', 'env',
            'storagePath' or 'registryAuth'.
            'registryAuth' is ignored by AYON server older than 1.16.7.

    """
    con = get_server_api_connection()
    return con.spawn_service(
        service_name=service_name,
        addon_name=addon_name,
        addon_version=addon_version,
        service=service,
        hostname=hostname,
        config=config,
    )


def update_service(
    service_name: str,
    should_run: Optional[bool] = None,
    hostname: Optional[str] = None,
    error: Optional[str] = None,
    config: Optional[dict[str, Any]] = None,
) -> None:
    """Update addon service.

    Requires administrator privileges.

    Args:
        service_name (str): Name of the service.
        should_run (Optional[bool]): Service should be running.
        hostname (Optional[str]): Name of host where service should run.
        error (Optional[str]): Error message. Ignored when service
            should be running.
        config (Optional[dict[str, Any]]): Service configuration
            values to change e.g. 'volumes', 'ports', 'memLimit',
            'user', 'env', 'storagePath' or 'registryAuth'.
            'registryAuth' is ignored by AYON server older than 1.16.7.

    Raises:
        UnsupportedServerVersion: 'error' is used with server version
            lower than 1.16.7.

    """
    con = get_server_api_connection()
    return con.update_service(
        service_name=service_name,
        should_run=should_run,
        hostname=hostname,
        error=error,
        config=config,
    )


def delete_service(
    service_name: str,
) -> None:
    """Delete addon service.

    Requires administrator privileges.

    Args:
        service_name (str): Name of the service.

    """
    con = get_server_api_connection()
    return con.delete_service(
        service_name=service_name,
    )


def get_hosts() -> list[dict[str, Any]]:
    """Get AYON service hosts (ASH) registered on server.

    Host is registered automatically when it sends heartbeat to server.

    Example output::

        [
            {
                "name": "my-host",
                "lastSeen": "2025-01-01T00:00:00",
                "health": {"cpu": 0.5, "mem": 42.0},
            }
        ]

    Returns:
        list[dict[str, Any]]: List of hosts.

    """
    con = get_server_api_connection()
    return con.get_hosts()


def get_sites(
    platform_name: Optional[str] = None,
    hostname: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Get sites registered on server.

    Non-manager users receive only sites they have used.

    Example output::

        [
            {
                "id": "site-id",
                "platform": "windows",
                "hostname": "my-machine",
                "version": "1.0.0",
                "users": ["admin"],
            }
        ]

    Args:
        platform_name (Optional[str]): Filter sites by platform name.
            Possible values are 'windows', 'linux' and 'darwin'.
        hostname (Optional[str]): Filter sites by machine hostname.

    Returns:
        list[dict[str, Any]]: List of sites.

    """
    con = get_server_api_connection()
    return con.get_sites(
        platform_name=platform_name,
        hostname=hostname,
    )


def delete_site(
    site_id: str,
) -> None:
    """Unregister site from server.

    Requires administrator privileges.

    Args:
        site_id (str): Site id.

    """
    con = get_server_api_connection()
    return con.delete_site(
        site_id=site_id,
    )


def get_restart_required() -> dict[str, Any]:
    """Get information whether server requires restart.

    Example output::

        {
            "required": True,
            "reason": "Server restart is required",
        }

    Returns:
        dict[str, Any]: Restart required information with keys
            'required' and 'reason'.

    """
    con = get_server_api_connection()
    return con.get_restart_required()


def set_restart_required(
    required: bool,
    reason: Optional[str] = None,
) -> None:
    """Set or clear the server restart required flag.

    This notifies administrators that the server needs to be restarted.
        Use 'trigger_server_restart' to actually restart the server.

    Args:
        required (bool): Server requires restart.
        reason (Optional[str]): Human-readable reason for the restart.

    """
    con = get_server_api_connection()
    return con.set_restart_required(
        required=required,
        reason=reason,
    )


def get_server_config_schema() -> dict[str, Any]:
    """Get JSON schema of server configuration.

    Returns:
        dict[str, Any]: Server configuration schema.

    """
    con = get_server_api_connection()
    return con.get_server_config_schema()


def update_server_config(
    config: dict[str, Any],
) -> None:
    """Partially update server configuration.

    Values are recursively merged into current server configuration.
        Keys that are not passed remain unchanged. Use the same
        structure as 'get_server_config' returns, e.g.
        '{"studio_name": "My Studio"}'.

    Requires administrator privileges.

    Args:
        config (dict[str, Any]): Server configuration values to change.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.15.9.

    """
    con = get_server_api_connection()
    return con.update_server_config(
        config=config,
    )


def get_enums() -> list[dict[str, Any]]:
    """Get available enum resolvers.

    Example output::

        [
            {
                "name": "statuses",
                "label": "Statuses",
                ...
            }
        ]

    Returns:
        list[dict[str, Any]]: List of enum resolvers information.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.16.4.

    """
    con = get_server_api_connection()
    return con.get_enums()


def get_enum(
    enum_name: str,
    project_name: Optional[str] = None,
    user_name: Optional[str] = None,
    context: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Get enum items resolved by server.

    Accepted context values depend on the enum resolver, use 'get_enums'
        to find out which parameters a resolver accepts.

    Example output::

        [
            {
                "value": "in_progress",
                "label": "In progress",
                ...
            }
        ]

    Args:
        enum_name (str): Name of the enum e.g. 'statuses'.
        project_name (Optional[str]): Project name for project context.
        user_name (Optional[str]): Resolve enum for different user.
            Only administrators can use this.
        context (Optional[dict[str, Any]]): Additional context
            parameters for the resolver. Lists are joined with comma.

    Returns:
        list[dict[str, Any]]: List of enum items.

    """
    con = get_server_api_connection()
    return con.get_enum(
        enum_name=enum_name,
        project_name=project_name,
        user_name=user_name,
        context=context,
    )


def get_reviewables(
    project_name: str,
    entity_type: ReviewablesEntityType,
    entity_ids: Iterable[str],
    *,
    latest: bool = False,
    latest_done: bool = False,
) -> list[dict[str, Any]]:
    """Get reviewables for multiple entities of one entity type.

    Each item in output represents a version with its reviewables.

    Args:
        project_name (str): Project name.
        entity_type (ReviewablesEntityType): Entity type of passed
            entity ids. Supported types are 'folder', 'product',
            'version' and 'task'.
        entity_ids (Iterable[str]): Entity ids for which reviewables
            should be returned.
        latest (bool): Return only reviewables of the latest version.
        latest_done (bool): Return only reviewables of the latest
            approved versions.

    Returns:
        list[dict[str, Any]]: Versions with reviewables.

    Raises:
        UnsupportedServerVersion: Server version is lower than 1.16.4.

    """
    con = get_server_api_connection()
    return con.get_reviewables(
        project_name=project_name,
        entity_type=entity_type,
        entity_ids=entity_ids,
        latest=latest,
        latest_done=latest_done,
    )


def get_version_reviewables(
    project_name: str,
    version_id: str,
    *,
    latest: bool = False,
    latest_done: bool = False,
) -> dict[str, Any]:
    """Get reviewables of a version.

    Notes:
        Server responds with an error if version does not have
            any reviewables and 'latest' or 'latest_done' is used.

    Args:
        project_name (str): Project name.
        version_id (str): Version id.
        latest (bool): Return only reviewables of the latest version.
        latest_done (bool): Return only reviewables of the latest
            approved versions.

    Returns:
        dict[str, Any]: Version information with reviewables.

    Raises:
        UnsupportedServerVersion: 'latest' or 'latest_done' is used
            with server version lower than 1.16.4.

    """
    con = get_server_api_connection()
    return con.get_version_reviewables(
        project_name=project_name,
        version_id=version_id,
        latest=latest,
        latest_done=latest_done,
    )


def get_product_reviewables(
    project_name: str,
    product_id: str,
    *,
    latest: bool = False,
    latest_done: bool = False,
) -> list[dict[str, Any]]:
    """Get reviewables of all versions of a product.

    Args:
        project_name (str): Project name.
        product_id (str): Product id.
        latest (bool): Return only reviewables of the latest version.
        latest_done (bool): Return only reviewables of the latest
            approved versions.

    Returns:
        list[dict[str, Any]]: Versions with reviewables.

    Raises:
        UnsupportedServerVersion: 'latest' or 'latest_done' is used
            with server version lower than 1.16.4.

    """
    con = get_server_api_connection()
    return con.get_product_reviewables(
        project_name=project_name,
        product_id=product_id,
        latest=latest,
        latest_done=latest_done,
    )


def get_folder_reviewables(
    project_name: str,
    folder_id: str,
    *,
    latest: bool = False,
    latest_done: bool = False,
) -> list[dict[str, Any]]:
    """Get reviewables of all versions under a folder.

    Args:
        project_name (str): Project name.
        folder_id (str): Folder id.
        latest (bool): Return only reviewables of the latest versions.
        latest_done (bool): Return only reviewables of the latest
            approved versions.

    Returns:
        list[dict[str, Any]]: Versions with reviewables.

    Raises:
        UnsupportedServerVersion: 'latest' or 'latest_done' is used
            with server version lower than 1.16.4.

    """
    con = get_server_api_connection()
    return con.get_folder_reviewables(
        project_name=project_name,
        folder_id=folder_id,
        latest=latest,
        latest_done=latest_done,
    )


def get_task_reviewables(
    project_name: str,
    task_id: str,
    *,
    latest: bool = False,
    latest_done: bool = False,
) -> list[dict[str, Any]]:
    """Get reviewables of all versions linked to a task.

    Args:
        project_name (str): Project name.
        task_id (str): Task id.
        latest (bool): Return only reviewables of the latest versions.
        latest_done (bool): Return only reviewables of the latest
            approved versions.

    Returns:
        list[dict[str, Any]]: Versions with reviewables.

    Raises:
        UnsupportedServerVersion: 'latest' or 'latest_done' is used
            with server version lower than 1.16.4.

    """
    con = get_server_api_connection()
    return con.get_task_reviewables(
        project_name=project_name,
        task_id=task_id,
        latest=latest,
        latest_done=latest_done,
    )


def sort_version_reviewables(
    project_name: str,
    version_id: str,
    reviewable_ids: list[str],
) -> None:
    """Change order of reviewables of a version.

    Args:
        project_name (str): Project name.
        version_id (str): Version id.
        reviewable_ids (list[str]): Reviewable (activity) ids in
            the desired order. Must contain all reviewables of
            the version.

    """
    con = get_server_api_connection()
    return con.sort_version_reviewables(
        project_name=project_name,
        version_id=version_id,
        reviewable_ids=reviewable_ids,
    )


def update_reviewable(
    project_name: str,
    version_id: str,
    reviewable_id: str,
    *,
    label: Optional[str] = None,
) -> None:
    """Update reviewable of a version.

    At this moment only label of reviewable can be changed.

    Args:
        project_name (str): Project name.
        version_id (str): Version id.
        reviewable_id (str): Reviewable (activity) id.
        label (Optional[str]): New label of reviewable.

    """
    con = get_server_api_connection()
    return con.update_reviewable(
        project_name=project_name,
        version_id=version_id,
        reviewable_id=reviewable_id,
        label=label,
    )
