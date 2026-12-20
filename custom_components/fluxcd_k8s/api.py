"""Kubernetes API client for FluxCD resources using kubernetes-asyncio."""

from __future__ import annotations

import logging
import ssl
import time
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from homeassistant.core import HomeAssistant
from kubernetes_asyncio import client, config
from kubernetes_asyncio.client import ApiClient, ApisApi, CustomObjectsApi
from kubernetes_asyncio.client.exceptions import ApiException

from .const import (
    ACCESS_MODE_IN_CLUSTER,
    FLUX_ARTIFACTGENERATOR,
    FLUX_AUTOMATION,
    FLUX_BUCKET,
    CONTROLLER_NAMESPACE_KINDS,
    DEFAULT_CONTROLLER_NAMESPACE,
    FLUX_CONTROLLER_NAMES,
    FLUX_DEPLOYMENTS,
    FLUX_EXTERNALARTIFACT,
    FLUX_FLUXINSTANCE,
    FLUX_FLUXREPORT,
    FLUX_GITREPOSITORY,
    FLUX_HELMCHART,
    FLUX_HELMRELEASE,
    FLUX_HELMREPOSITORY,
    FLUX_IMAGEPOLICY,
    FLUX_IMAGEREPOSITORY,
    FLUX_IMAGEUPDATEAUTOMATION,
    FLUX_KUSTOMIZATION,
    FLUX_OCIREPOSITORY,
    FLUX_RECEIVER,
    FLUX_RESOURCES,
    FLUX_RESOURCESET,
    FLUX_RESOURCESETINPUTPROVIDER,
    FLUX_SOURCES,
    MISSING_CRD_RECHECK_SECONDS,
)
from .kubeconfig import (
    KubeconfigNotFound,
    get_search_dirs_for_hass,
    require_kubeconfig_path,
)
from .models import FluxResource, parse_controller_deployment, parse_flux_resource

_LOGGER = logging.getLogger(__name__)
# Match upstream kubernetes_asyncio REST client default (2 MiB) so large watch/list
# responses still fit without reducing behavior or increasing memory use beyond default.
KUBERNETES_CLIENT_READ_BUFFER_SIZE = 2**21


class FluxKubernetesClient:
    """Async client for fetching FluxCD custom resources from Kubernetes.

    Supports both in-cluster and kubeconfig-based authentication.
    """

    _cached_user_agent: str | None = None

    def __init__(
        self,
        access_mode: str,
        kubeconfig_path: str = "",
        namespace: str = "",
        label_selector: str = "",
        *,
        hass: HomeAssistant,
        controller_namespace: str = DEFAULT_CONTROLLER_NAMESPACE,
    ) -> None:
        """Initialize the FluxCD client.

        Args:
            access_mode: Either 'in_cluster' or 'kubeconfig'.
            kubeconfig_path: Path to kubeconfig file (required if access_mode is 'kubeconfig').
            namespace: Kubernetes namespace to scope queries. Empty string means all namespaces.
            label_selector: Optional Kubernetes label selector to filter resources.
            controller_namespace: Namespace of the Flux controllers and the
                Flux Operator (and its FluxReport).
            hass: Home Assistant instance used to run blocking calls in the executor.
        """
        if hass is None:
            raise ValueError("hass is required")

        self._hass = hass
        self._access_mode = access_mode
        self._kubeconfig_path = kubeconfig_path
        self._namespace = namespace
        self._label_selector = label_selector
        self._controller_namespace = controller_namespace or DEFAULT_CONTROLLER_NAMESPACE
        self._api_client: ApiClient | None = None
        # (group, plural) -> API version the cluster serves, when it differs
        # from the one in const.py
        self._resolved_versions: dict[tuple[str, str], str] = {}
        # (group, plural) -> monotonic time until which a kind confirmed as
        # not installed is skipped
        self._missing_until: dict[tuple[str, str], float] = {}
        # Kinds whose discovery failure was already reported
        self._discovery_warned: set[tuple[str, str]] = set()
        # API group -> served versions, fetched at most once per poll
        self._api_groups: dict[str, list[str]] | None = None
        # Kinds read completely during the poll in progress, and during the
        # last finished poll (see complete_kinds)
        self._poll_complete: set[str] = set()
        self._complete_kinds: frozenset[str] = frozenset()

    async def async_init(self) -> None:
        """Initialize the Kubernetes API client.

        Loads the appropriate configuration based on access_mode and
        creates the API client instance.
        """
        if self._access_mode == ACCESS_MODE_IN_CLUSTER:
            # load_incluster_config() configures the global default client
            # settings from the pod's service account credentials
            await self._hass.async_add_executor_job(config.load_incluster_config)
            self._api_client = await self._async_create_api_client()
        else:
            kubeconfig = await self._hass.async_add_executor_job(
                self._load_kubeconfig,
                self._kubeconfig_path or None,
                get_search_dirs_for_hass(self._hass),
            )
            client_configuration = client.Configuration()
            await config.load_kube_config_from_dict(
                config_dict=kubeconfig,
                client_configuration=client_configuration,
            )
            self._api_client = await self._async_create_api_client(client_configuration)

    @staticmethod
    def _load_kubeconfig(
        config_file: str | None, search_dirs: list[str] | None = None
    ) -> object:
        """Load kubeconfig contents while keeping blocking file I/O off the event loop.

        Resolves ``~``/environment variables in the configured path and falls
        back to the well-known kubeconfig locations when no path is set.
        """
        kubeconfig_path = require_kubeconfig_path(config_file, search_dirs)
        _LOGGER.debug("Loading kubeconfig from %s", kubeconfig_path)
        try:
            merged = config.kube_config.KubeConfigMerger(kubeconfig_path).config
        except Exception as err:
            # An empty or non-mapping file makes KubeConfigMerger fail deep
            # inside the library; report the file we chose instead.
            raise KubeconfigNotFound(
                f"The kubeconfig file at '{kubeconfig_path}' is empty or is not "
                f"valid kubeconfig YAML: {err}"
            ) from err
        if merged is None:
            raise KubeconfigNotFound(
                f"The kubeconfig file at '{kubeconfig_path}' is empty."
            )
        return merged

    @staticmethod
    def _create_ssl_context(
        ca_cert: str | None,
        cert_file: str | None,
        key_file: str | None,
        verify_ssl: bool = True,
        disable_strict_ssl_verification: bool = False,
    ) -> ssl.SSLContext:
        """Create an SSL context, including optional client cert loading.

        Mirrors kubernetes-asyncio's RESTClientObject: a kubeconfig with
        ``insecure-skip-tls-verify: true`` sets ``verify_ssl`` to False, which
        turns certificate and hostname checks off.
        """
        ssl_context = ssl.create_default_context(cafile=ca_cert)
        if cert_file:
            ssl_context.load_cert_chain(cert_file, keyfile=key_file)
        if not verify_ssl:
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE
        if disable_strict_ssl_verification:
            ssl_context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        return ssl_context

    async def _async_create_api_client(
        self, client_configuration: client.Configuration | None = None
    ) -> ApiClient:
        """Create ApiClient while keeping certificate file reads off the event loop."""
        configuration = client_configuration or client.Configuration.get_default_copy()
        ssl_context = await self._hass.async_add_executor_job(
            self._create_ssl_context,
            configuration.ssl_ca_cert,
            configuration.cert_file,
            configuration.key_file,
            bool(getattr(configuration, "verify_ssl", True)),
            bool(getattr(configuration, "disable_strict_ssl_verification", False)),
        )
        if self.__class__._cached_user_agent is None:
            kubernetes_asyncio_version = await self._hass.async_add_executor_job(
                self._get_kubernetes_asyncio_version
            )
            self.__class__._cached_user_agent = self._default_user_agent(
                kubernetes_asyncio_version
            )
        user_agent = self.__class__._cached_user_agent

        cert_file = configuration.cert_file
        key_file = configuration.key_file
        # Prevent RESTClientObject from re-reading cert/key files on the event loop.
        configuration.cert_file = None
        configuration.key_file = None
        try:
            return self._build_api_client_with_ssl_context(
                configuration, ssl_context, user_agent
            )
        finally:
            configuration.cert_file = cert_file
            configuration.key_file = key_file

    @staticmethod
    def _build_api_client_with_ssl_context(
        configuration: client.Configuration,
        ssl_context: ssl.SSLContext,
        user_agent: str | None = None,
    ) -> ApiClient:
        """Build ApiClient using a preloaded SSL context (no sync cert file reads).

        ApiClient.__init__ constructs RESTClientObject, which synchronously loads cert
        files into an SSL context. We avoid that path here so file reads stay off-loop.
        """
        import aiohttp
        from kubernetes_asyncio.client import rest

        connector = aiohttp.TCPConnector(
            limit=configuration.connection_pool_maxsize,
            ssl=ssl_context,
        )

        rest_client = rest.RESTClientObject.__new__(rest.RESTClientObject)
        rest_client.server_hostname = configuration.tls_server_name
        rest_client.proxy = configuration.proxy
        rest_client.proxy_headers = configuration.proxy_headers
        rest_client.pool_manager = aiohttp.ClientSession(
            connector=connector,
            # Configuration.trust_env exists from kubernetes-asyncio 37 on
            trust_env=getattr(configuration, "trust_env", True),
            read_bufsize=KUBERNETES_CLIENT_READ_BUFFER_SIZE,
        )

        # We intentionally bypass ApiClient.__init__ because it would rebuild SSL context
        # and re-read cert files on the event loop.
        api_client = ApiClient.__new__(ApiClient)
        api_client.configuration = configuration
        api_client.pool_threads = 1
        api_client.rest_client = rest_client
        api_client.default_headers = {}
        api_client.cookie = None
        api_client.user_agent = user_agent or FluxKubernetesClient._default_user_agent()
        api_client.client_side_validation = configuration.client_side_validation
        return api_client

    @staticmethod
    def _get_kubernetes_asyncio_version() -> str | None:
        """Return the installed kubernetes-asyncio version (may perform disk I/O)."""
        try:
            return version("kubernetes-asyncio")
        except PackageNotFoundError:
            return None

    @staticmethod
    def _default_user_agent(kubernetes_asyncio_version: str | None = None) -> str:
        """Return a user agent aligned with installed kubernetes-asyncio version."""
        if kubernetes_asyncio_version:
            return f"OpenAPI-Generator/{kubernetes_asyncio_version}/python"
        return "OpenAPI-Generator/python"

    async def async_close(self) -> None:
        """Close the Kubernetes API client connection."""
        if self._api_client:
            await self._api_client.close()
            self._api_client = None

    async def async_test_connection(self) -> bool:
        """Test the connection to the Kubernetes cluster.

        Returns True if the cluster is reachable, False otherwise.
        """
        if not self._api_client:
            await self.async_init()
        try:
            version_api = client.VersionApi(self._api_client)
            await version_api.get_code()
            return True
        except Exception:
            _LOGGER.exception("Failed to connect to Kubernetes cluster")
            return False

    async def async_check_label_selector(self, label_selector: str) -> bool:
        """Return False if the API server rejects a label selector.

        Lists at most one Deployment in the controller namespace with the
        selector: a malformed selector is answered with HTTP 400 before any
        object is read.  No access (401/403) or a missing namespace (404) says
        nothing about the selector, so those count as accepted.  Connection
        errors are raised to the caller.
        """
        if not self._api_client:
            await self.async_init()
        apps_api = client.AppsV1Api(self._api_client)
        try:
            await apps_api.list_namespaced_deployment(
                namespace=self._controller_namespace,
                label_selector=label_selector,
                limit=1,
            )
        except ApiException as exc:
            if exc.status == 400:
                return False
            if exc.status in (401, 403, 404):
                _LOGGER.debug(
                    "Could not check the label selector (HTTP %s); accepting it",
                    exc.status,
                )
                return True
            raise
        return True

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    @property
    def complete_kinds(self) -> frozenset[str]:
        """Kinds the last full poll read completely.

        A kind is complete only when its list call succeeded, the answer was
        not cut short (no continue token) and every item parsed; for
        ControllerComponent, when the Deployments list succeeded and every
        controller Deployment parsed.  A kind that is not installed, could not
        be looked up, or failed in any way is not complete: its absence from
        the results says nothing about whether its resources still exist.
        """
        return self._complete_kinds

    async def async_get_all_flux_resources(self) -> list[FluxResource]:
        """Fetch all FluxCD resources from the Kubernetes cluster.

        Iterates over each FluxCD resource kind across both Sources and
        Deployments categories and fetches them using the CustomObjectsApi.
        Also fetches FluxCD controller Deployments from the controller namespace.

        Returns a list of parsed FluxResource objects.
        """
        if not self._api_client:
            await self.async_init()

        custom_api = CustomObjectsApi(self._api_client)
        all_resources: list[FluxResource] = []
        self._api_groups = None
        self._poll_complete = set()

        for flux_crd in FLUX_RESOURCES:
            try:
                all_resources.extend(await self._async_list_kind(custom_api, flux_crd))
            except Exception:
                _LOGGER.warning(
                    "Failed to fetch %s resources, skipping",
                    flux_crd["kind"],
                    exc_info=True,
                )

        # Also fetch FluxCD controller deployments
        all_resources.extend(await self.async_get_flux_controllers())

        self._complete_kinds = frozenset(self._poll_complete)
        return all_resources

    # ------------------------------------------------------------------
    # Grouped fetch functions
    # ------------------------------------------------------------------

    async def async_fetch_sources(self) -> list[FluxResource]:
        """Fetch all FluxCD Source resources."""
        return await self._async_fetch_group(FLUX_SOURCES)

    async def async_fetch_deployments(self) -> list[FluxResource]:
        """Fetch all FluxCD Deployment resources."""
        return await self._async_fetch_group(FLUX_DEPLOYMENTS)

    async def async_fetch_automation(self) -> list[FluxResource]:
        """Fetch all FluxCD Automation resources (image automation, Receivers)."""
        return await self._async_fetch_group(FLUX_AUTOMATION)

    # ------------------------------------------------------------------
    # Per-resource-type fetch functions
    # ------------------------------------------------------------------

    async def async_fetch_gitrepositories(self) -> list[FluxResource]:
        """Fetch GitRepository resources."""
        return await self._async_fetch_single_kind(FLUX_GITREPOSITORY)

    async def async_fetch_helmrepositories(self) -> list[FluxResource]:
        """Fetch HelmRepository resources."""
        return await self._async_fetch_single_kind(FLUX_HELMREPOSITORY)

    async def async_fetch_helmcharts(self) -> list[FluxResource]:
        """Fetch HelmChart resources."""
        return await self._async_fetch_single_kind(FLUX_HELMCHART)

    async def async_fetch_buckets(self) -> list[FluxResource]:
        """Fetch Bucket resources."""
        return await self._async_fetch_single_kind(FLUX_BUCKET)

    async def async_fetch_ocirepositories(self) -> list[FluxResource]:
        """Fetch OCIRepository resources."""
        return await self._async_fetch_single_kind(FLUX_OCIREPOSITORY)

    async def async_fetch_artifactgenerators(self) -> list[FluxResource]:
        """Fetch ArtifactGenerator resources."""
        return await self._async_fetch_single_kind(FLUX_ARTIFACTGENERATOR)

    async def async_fetch_externalartifacts(self) -> list[FluxResource]:
        """Fetch ExternalArtifact resources."""
        return await self._async_fetch_single_kind(FLUX_EXTERNALARTIFACT)

    async def async_fetch_resourcesetinputproviders(self) -> list[FluxResource]:
        """Fetch ResourceSetInputProvider resources."""
        return await self._async_fetch_single_kind(FLUX_RESOURCESETINPUTPROVIDER)

    async def async_fetch_kustomizations(self) -> list[FluxResource]:
        """Fetch Kustomization resources."""
        return await self._async_fetch_single_kind(FLUX_KUSTOMIZATION)

    async def async_fetch_helmreleases(self) -> list[FluxResource]:
        """Fetch HelmRelease resources."""
        return await self._async_fetch_single_kind(FLUX_HELMRELEASE)

    async def async_fetch_fluxinstances(self) -> list[FluxResource]:
        """Fetch FluxInstance resources."""
        return await self._async_fetch_single_kind(FLUX_FLUXINSTANCE)

    async def async_fetch_resourcesets(self) -> list[FluxResource]:
        """Fetch ResourceSet resources."""
        return await self._async_fetch_single_kind(FLUX_RESOURCESET)

    async def async_fetch_imagerepositories(self) -> list[FluxResource]:
        """Fetch ImageRepository resources."""
        return await self._async_fetch_single_kind(FLUX_IMAGEREPOSITORY)

    async def async_fetch_imagepolicies(self) -> list[FluxResource]:
        """Fetch ImagePolicy resources."""
        return await self._async_fetch_single_kind(FLUX_IMAGEPOLICY)

    async def async_fetch_imageupdateautomations(self) -> list[FluxResource]:
        """Fetch ImageUpdateAutomation resources."""
        return await self._async_fetch_single_kind(FLUX_IMAGEUPDATEAUTOMATION)

    async def async_fetch_receivers(self) -> list[FluxResource]:
        """Fetch Receiver resources."""
        return await self._async_fetch_single_kind(FLUX_RECEIVER)

    async def async_fetch_fluxreports(self) -> list[FluxResource]:
        """Fetch FluxReport resources (one per Flux Operator, named "flux")."""
        return await self._async_fetch_single_kind(FLUX_FLUXREPORT)

    async def async_get_flux_controllers(self) -> list[FluxResource]:
        """Fetch FluxCD controller Deployments from the controller namespace.

        Queries the Kubernetes AppsV1 API for Deployments in the controller
        namespace (flux-system unless configured otherwise) and returns only the known FluxCD controller names as
        FluxResource objects with kind 'ControllerComponent'.  Missing
        controllers are handled gracefully — they simply do not appear in the
        returned list.
        """
        if not self._api_client:
            await self.async_init()

        apps_api = client.AppsV1Api(self._api_client)
        results: list[FluxResource] = []
        try:
            response = await apps_api.list_namespaced_deployment(
                namespace=self._controller_namespace
            )
            complete = not getattr(response.metadata, "_continue", None)
            for deployment in response.items:
                dep_name = deployment.metadata.name if deployment.metadata else ""
                if dep_name not in FLUX_CONTROLLER_NAMES:
                    continue
                try:
                    raw = self._api_client.sanitize_for_serialization(deployment)
                    results.append(parse_controller_deployment(raw))
                except Exception:
                    complete = False
                    _LOGGER.warning(
                        "Failed to parse controller deployment: %s",
                        dep_name,
                        exc_info=True,
                    )
            if complete:
                self._poll_complete.add("ControllerComponent")
        except Exception:
            _LOGGER.warning(
                "Failed to fetch FluxCD controller components, skipping",
                exc_info=True,
            )
        return results

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _async_fetch_group(
        self, crd_list: list[dict[str, str]]
    ) -> list[FluxResource]:
        """Fetch all resources for a list of CRD definitions."""
        if not self._api_client:
            await self.async_init()

        custom_api = CustomObjectsApi(self._api_client)
        results: list[FluxResource] = []
        self._api_groups = None

        for flux_crd in crd_list:
            try:
                results.extend(await self._async_list_kind(custom_api, flux_crd))
            except Exception:
                _LOGGER.warning(
                    "Failed to fetch %s resources, skipping",
                    flux_crd["kind"],
                    exc_info=True,
                )

        return results

    async def _async_fetch_single_kind(
        self, flux_crd: dict[str, str]
    ) -> list[FluxResource]:
        """Fetch resources for a single CRD definition."""
        if not self._api_client:
            await self.async_init()

        custom_api = CustomObjectsApi(self._api_client)
        self._api_groups = None
        try:
            return await self._async_list_kind(custom_api, flux_crd)
        except Exception:
            _LOGGER.warning(
                "Failed to fetch %s resources",
                flux_crd["kind"],
                exc_info=True,
            )
            return []

    async def _async_list_kind(
        self, custom_api: CustomObjectsApi, flux_crd: dict[str, str]
    ) -> list[FluxResource]:
        """List one resource kind, following the API version the cluster serves.

        The version from const.py (or one found earlier) is tried first, so the
        normal case costs a single request.  A 404 means that version is not
        served: the cluster is then asked which versions it does serve, and the
        answer is remembered.  A kind that is confirmed as not installed is
        skipped for MISSING_CRD_RECHECK_SECONDS before it is checked again.

        Returns an empty list when the kind is not installed.  Errors other
        than 404 are raised to the caller.
        """
        group = flux_crd["group"]
        plural = flux_crd["plural"]
        kind = flux_crd["kind"]
        key = (group, plural)

        missing_until = self._missing_until.get(key)
        if missing_until is not None:
            if time.monotonic() < missing_until:
                return []
            del self._missing_until[key]

        version = self._resolved_versions.get(key, flux_crd["version"])
        try:
            return await self._async_list_flux_resource(
                custom_api,
                group=group,
                version=version,
                plural=plural,
                kind=kind,
                category=flux_crd["category"],
            )
        except ApiException as exc:
            if exc.status != 404:
                raise

        # The version we tried is gone (or was never there).  Ask the cluster.
        try:
            served = await self._async_discover_versions(custom_api, group, plural)
        except Exception:
            # Not evidence that the kind is missing: try again on the next poll,
            # starting from the version in const.py.
            self._resolved_versions.pop(key, None)
            if key not in self._discovery_warned:
                self._discovery_warned.add(key)
                _LOGGER.warning(
                    "%s/%s returned 404 for %s and the cluster's API versions "
                    "could not be looked up; skipping %s for now",
                    group,
                    version,
                    plural,
                    kind,
                    exc_info=True,
                )
            return []

        self._discovery_warned.discard(key)

        if not served:
            self._resolved_versions.pop(key, None)
            self._missing_until[key] = time.monotonic() + MISSING_CRD_RECHECK_SECONDS
            _LOGGER.debug("%s CRD is not available on this cluster, skipping", kind)
            return []

        if version in served:
            # The kind exists at this version, so the 404 was about something
            # else, such as a namespace that does not exist.
            _LOGGER.debug(
                "%s/%s serves %s but listing it returned 404, skipping",
                group,
                version,
                plural,
            )
            return []

        new_version = served[0]
        self._resolved_versions[key] = new_version
        _LOGGER.info(
            "%s is served as %s/%s on this cluster (not %s), using that version",
            kind,
            group,
            new_version,
            version,
        )
        try:
            return await self._async_list_flux_resource(
                custom_api,
                group=group,
                version=new_version,
                plural=plural,
                kind=kind,
                category=flux_crd["category"],
            )
        except ApiException as exc:
            if exc.status != 404:
                raise
            _LOGGER.debug(
                "%s/%s serves %s but listing it returned 404, skipping",
                group,
                new_version,
                plural,
            )
            return []

    async def _async_discover_versions(
        self, custom_api: CustomObjectsApi, group: str, plural: str
    ) -> list[str]:
        """Return the versions of an API group that serve a resource.

        The group's preferred version comes first.  An empty list means the
        group or the resource is not installed.
        """
        if self._api_groups is None:
            group_list = await ApisApi(self._api_client).get_api_versions()
            api_groups: dict[str, list[str]] = {}
            for api_group in group_list.groups or []:
                versions = [v.version for v in api_group.versions or []]
                preferred = (
                    api_group.preferred_version.version
                    if api_group.preferred_version
                    else None
                )
                if preferred in versions:
                    versions.remove(preferred)
                    versions.insert(0, preferred)
                api_groups[api_group.name] = versions
            self._api_groups = api_groups

        served: list[str] = []
        for version in self._api_groups.get(group, []):
            try:
                resource_list = await custom_api.get_api_resources(group, version)
            except ApiException as exc:
                if exc.status == 404:
                    continue
                raise
            if any(res.name == plural for res in resource_list.resources or []):
                served.append(version)
        return served

    async def _async_list_flux_resource(
        self,
        custom_api: CustomObjectsApi,
        group: str,
        version: str,
        plural: str,
        kind: str,
        category: str,
    ) -> list[FluxResource]:
        """Fetch a specific FluxCD resource kind from the cluster.

        Uses list_namespaced_custom_object if a namespace is specified,
        otherwise uses list_cluster_custom_object to query all namespaces.
        Kinds in CONTROLLER_NAMESPACE_KINDS are always listed in the
        controller namespace, without the label selector.
        """
        kwargs: dict[str, Any] = {}
        namespace = self._namespace
        if kind in CONTROLLER_NAMESPACE_KINDS:
            # Flux's own report: always in the controller namespace, and the
            # operator does not carry user labels over to it
            namespace = self._controller_namespace
        elif self._label_selector:
            kwargs["label_selector"] = self._label_selector

        if namespace:
            # Fetch resources from a specific namespace
            response = await custom_api.list_namespaced_custom_object(
                group=group,
                version=version,
                namespace=namespace,
                plural=plural,
                **kwargs,
            )
        else:
            # Fetch resources from all namespaces
            response = await custom_api.list_cluster_custom_object(
                group=group,
                version=version,
                plural=plural,
                **kwargs,
            )

        items: list[dict[str, Any]] = response.get("items", [])
        resources: list[FluxResource] = []
        # A continue token means the server cut the list short (the
        # integration never asks for pages, so this should not happen)
        complete = not (response.get("metadata") or {}).get("continue")
        for item in items:
            try:
                resources.append(parse_flux_resource(item, kind, category))
            except Exception:
                complete = False
                _LOGGER.warning(
                    "Failed to parse %s resource: %s",
                    kind,
                    item.get("metadata", {}).get("name", "unknown"),
                    exc_info=True,
                )

        if complete:
            self._poll_complete.add(kind)
        _LOGGER.debug("Fetched %d %s resources", len(resources), kind)
        return resources
