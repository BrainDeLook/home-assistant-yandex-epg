"""Configuration for the Russian EPG."""
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import DOMAIN
from .providers import CHANNELS


def schema(options):
    return vol.Schema({
        vol.Required("selected_channels", default=options.get("selected_channels", list(CHANNELS)[:4])):
            vol.All(selector.SelectSelector(selector.SelectSelectorConfig(
                options=[{"value": k, "label": v[0]} for k, v in CHANNELS.items()],
                multiple=True, mode=selector.SelectSelectorMode.DROPDOWN)), vol.Length(min=1)),
        vol.Required("region", default=options.get("region", 213)):
            vol.All(vol.Coerce(int), vol.Range(min=1, max=99999999)),
        vol.Required("full_schedule", default=options.get("full_schedule", False)): bool,
    })


class EpgFlow(config_entries.ConfigFlow, domain=DOMAIN):
    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title="Russia 2", data=user_input)
        return self.async_show_form(step_id="user", data_schema=schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()


class Options(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})
        return self.async_show_form(step_id="init", data_schema=schema(
            {**self.config_entry.data, **self.config_entry.options}))
