"""Config flow for Wiser by Feller integration."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import ClientResponseError, ConnectionTimeoutError, InvalidUrlClientError
from aiohttp.client_exceptions import ClientError
from aiowiserbyfeller import (
    Auth,
    AuthorizationFailed,
    UnauthorizedUser,
    UnsuccessfulRequest,
    WiserByFellerAPI,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    BINARY_SENSOR_DOMAIN_BINARY,
    BINARY_SENSOR_DOMAIN_SENSOR,
    CONF_IMPORTUSER,
    DEFAULT_API_USER,
    DEFAULT_IMPORT_USER,
    DOMAIN,
    IMPORT_USER_UNKNOWN,
    OPTIONS_ALLOW_MISSING_GATEWAY_DATA,
    OPTIONS_BINARY_SENSOR_DOMAIN,
)
from .exceptions import CannotConnect, InvalidAuth
from .validation import vol

_LOGGER = logging.getLogger(__name__)


def _import_user_form_default(stored: str | None) -> str:
    """Resolve the import user prefilled in a form.

    A missing or unknown stored value must not be offered as an actual default
    (it would be sent to claim() verbatim), so fall back to the real default.
    """
    if not stored or stored == IMPORT_USER_UNKNOWN:
        return DEFAULT_IMPORT_USER
    return stored


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(OPTIONS_ALLOW_MISSING_GATEWAY_DATA, default=False): bool,
        vol.Required(
            OPTIONS_BINARY_SENSOR_DOMAIN, default=BINARY_SENSOR_DOMAIN_BINARY
        ): SelectSelector(
            SelectSelectorConfig(
                options=[BINARY_SENSOR_DOMAIN_BINARY, BINARY_SENSOR_DOMAIN_SENSOR],
                mode=SelectSelectorMode.DROPDOWN,
                translation_key="binary_sensor_domain",
            )
        ),
    }
)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Wiser by Feller."""

    VERSION = 2
    MINOR_VERSION = 1

    _discovered_host: str | None = None
    _discovered_name: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        if self._discovered_name and self._discovered_host:
            name = (
                f"{self._discovered_name} (µGateway)"
                if self._discovered_name != "µGateway"
                else self._discovered_name
            )
            self.context["title_placeholders"] = {
                "name": name,
                "host": self._discovered_host,
            }

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await self.validate_input(self.hass, user_input)
            except (CannotConnect, UnsuccessfulRequest) as e:
                err = str(e)

                if "not a directory" in err:
                    errors["base"] = "invalid_import_user"
                elif "no site info" in err:
                    errors["base"] = "no_site_info"
                else:
                    errors["base"] = "cannot_connect"

                _LOGGER.exception("Failed to connect: %s", err)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
                _LOGGER.exception("Invalid authentication")
            except AbortFlow:
                raise
            except ClientResponseError as e:
                if e.status == 404:
                    return self.async_abort(reason="not_wiser_gateway")

                errors["base"] = "unknown"
                _LOGGER.exception("Unexpected exception")
            except (ConnectionTimeoutError, TimeoutError):
                errors["base"] = "connection_timeout"
                _LOGGER.exception("Connection timeout")
            except InvalidUrlClientError:
                errors["base"] = "invalid_host"
            except Exception:
                errors["base"] = "unknown"
                _LOGGER.exception("Unexpected exception")
            else:
                return self.async_create_entry(title=info["title"], data=info)

        # Dynamically set the default value for CONF_HOST
        step_user_data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_HOST, default=self._discovered_host or vol.UNDEFINED
                ): cv.string,
                vol.Required(CONF_USERNAME, default=DEFAULT_API_USER): cv.string,
                vol.Required(CONF_IMPORTUSER, default=DEFAULT_IMPORT_USER): cv.string,
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=step_user_data_schema,
            errors=errors,
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by discovery."""
        try:
            session = async_get_clientsession(self.hass)
            auth = Auth(session, discovery_info.ip)
            api = WiserByFellerAPI(auth)
            info = await api.async_get_info()
        except Exception:  # noqa: BLE001
            return self.async_abort(reason="not_wiser_gateway")

        await self.async_set_unique_id(info["sn"])
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
        self._async_abort_entries_match({CONF_HOST: discovery_info.ip})
        self._discovered_host = discovery_info.ip
        try:
            site = await api.async_get_site_info()
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug(
                "Unable to fetch site info during DHCP discovery for %s: %s",
                discovery_info.ip,
                err,
            )
            site = {}
        self._discovered_name = site.get("name", info.get("hostname", "µGateway"))

        return await self.async_step_user()

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a flow initialized by discovery (mdns)."""

        try:
            host = discovery_info.host
            session = async_get_clientsession(self.hass)
            auth = Auth(session, host)
            api = WiserByFellerAPI(auth)
            info = await api.async_get_info()
        except Exception:  # noqa: BLE001
            return self.async_abort(reason="not_wiser_gateway")

        await self.async_set_unique_id(info["sn"])
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})
        self._async_abort_entries_match({CONF_HOST: host})
        self._discovered_host = host
        try:
            site = await api.async_get_site_info()
        except (ClientError, TimeoutError, UnsuccessfulRequest) as err:
            _LOGGER.debug(
                "Unable to fetch site info during zeroconf discovery for %s: %s",
                host,
                err,
            )
            site = {}
        self._discovered_name = site.get("name", info.get("hostname", "µGateway"))

        return await self.async_step_user()

    async def validate_input(
        self,
        hass: HomeAssistant,
        user_input: dict[str, Any],
        allow_existing: bool = False,
        existing_token: str | None = None,
    ) -> dict[str, Any]:
        """Validate user input for µGateway setup."""
        session = async_get_clientsession(hass)
        auth = Auth(session, user_input[CONF_HOST], token=existing_token)
        api = WiserByFellerAPI(auth)
        info = await api.async_get_info()
        site = await api.async_get_site_info()

        await self.async_set_unique_id(info["sn"])
        if not allow_existing:
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: user_input[CONF_HOST]}
            )
            self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})

        token: str | None = None
        if existing_token:
            try:
                if await auth.is_valid_login():
                    token = existing_token
            except (AuthorizationFailed, ClientError, TimeoutError):
                token = None

        if token is None:
            try:
                token = await auth.claim(
                    user_input[CONF_USERNAME], user_input[CONF_IMPORTUSER]
                )
            except (AuthorizationFailed, ClientError) as err:
                raise CannotConnect(str(err)) from err

        return {
            "title": site.get("name", info.get("hostname", "µGateway")),
            "token": token,
            "sn": info["sn"],
            "host": user_input[CONF_HOST],
            "username": user_input[CONF_USERNAME],
            CONF_IMPORTUSER: user_input[CONF_IMPORTUSER],
        }

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of an existing entry (e.g. host IP changed)."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                info = await self.validate_input(
                    self.hass,
                    user_input,
                    allow_existing=True,
                    existing_token=reconfigure_entry.data.get("token"),
                )
            except (CannotConnect, UnsuccessfulRequest) as e:
                err = str(e)
                if "not a directory" in err:
                    errors["base"] = "invalid_import_user"
                elif "no site info" in err:
                    errors["base"] = "no_site_info"
                else:
                    errors["base"] = "cannot_connect"
                _LOGGER.exception("Failed to connect: %s", err)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
                _LOGGER.exception("Invalid authentication")
            except ClientResponseError as e:
                if e.status == 404:
                    return self.async_abort(reason="not_wiser_gateway")
                errors["base"] = "cannot_connect"
                _LOGGER.exception("Unexpected exception")
            except (ConnectionTimeoutError, TimeoutError):
                errors["base"] = "connection_timeout"
                _LOGGER.exception("Connection timeout")
            except InvalidUrlClientError:
                errors["base"] = "invalid_host"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(reconfigure_entry, data=info)

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOST,
                        default=reconfigure_entry.data.get(CONF_HOST),
                    ): cv.string,
                    vol.Required(
                        CONF_USERNAME,
                        default=reconfigure_entry.data.get(
                            CONF_USERNAME, DEFAULT_API_USER
                        ),
                    ): cv.string,
                    vol.Required(
                        CONF_IMPORTUSER,
                        default=_import_user_form_default(
                            reconfigure_entry.data.get(CONF_IMPORTUSER)
                        ),
                    ): cv.string,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle configuration by re-auth."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle re-authentication with new credentials."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await self.validate_input(self.hass, user_input, True)
            except (CannotConnect, UnsuccessfulRequest) as err:
                err_str = str(err)
                if "not a directory" in err_str:
                    errors["base"] = "invalid_import_user"
                elif "no site info" in err_str:
                    errors["base"] = "no_site_info"
                else:
                    errors["base"] = "cannot_connect"
            except (InvalidAuth, UnauthorizedUser):
                errors["base"] = "invalid_auth"
            except ClientResponseError as err:
                if err.status == 404:
                    return self.async_abort(reason="not_wiser_gateway")
                errors["base"] = "cannot_connect"
            except (ConnectionTimeoutError, TimeoutError):
                errors["base"] = "connection_timeout"
            except InvalidUrlClientError:
                errors["base"] = "invalid_host"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data=info,
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOST, default=reauth_entry.data.get(CONF_HOST)
                    ): str,
                    vol.Required(
                        CONF_USERNAME,
                        default=reauth_entry.data.get(CONF_USERNAME, DEFAULT_API_USER),
                    ): str,
                    vol.Required(
                        CONF_IMPORTUSER,
                        default=_import_user_form_default(
                            reauth_entry.data.get(CONF_IMPORTUSER)
                        ),
                    ): str,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowHandler:
        """Get the options flow for this handler."""
        return OptionsFlowHandler()


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Handles options flow for the component."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            old_domain = self.config_entry.options.get(
                OPTIONS_BINARY_SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN_BINARY
            )
            new_domain = user_input.get(
                OPTIONS_BINARY_SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN_BINARY
            )
            if new_domain != old_domain:
                registry = er.async_get(self.hass)
                for entity_entry in list(
                    er.async_entries_for_config_entry(
                        registry, self.config_entry.entry_id
                    )
                ):
                    if entity_entry.domain == old_domain and (
                        entity_entry.unique_id.endswith(("_rain", "_hail", "_window"))
                    ):
                        registry.async_remove(entity_entry.entity_id)
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
