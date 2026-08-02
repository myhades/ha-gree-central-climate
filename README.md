# Gree Central Climate

Custom Home Assistant integration for Gree central climate systems.

This project is based on the original `gree2` project by xcy1231 and has been updated to follow current Home Assistant integration guidelines.


## Install

### Method 1: Through HACS

Navigate to `HACS` -> `Integrations` -> `Gree Central Climate`, or use the button below.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=myhades&repository=ha-gree-central-climate&category=integration)

### Method 2: Manually

Copy the folder `/custom_components/gree_central` into your Home Assistant `/config/custom_components` directory.


## Setup

Add the integration from:

`Settings` -> `Devices & services` -> `Add integration` -> `Gree Central Climate`

Or use the button below:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=gree_central)


## Options

Open `Settings` -> `Devices & services` -> `Gree Central Climate` -> `Configure`.

### Fake Server

Fill in `Fake server IP address` with the IP address of your Home Assistant host to enable the local fake server. Leave it blank to disable it. If enabled, you must add a local DNS record which points `dis.gree.com` to that same IP.

### Temperature Reading

Each indoor unit has its own temperature sensor field in options. Enter another Home Assistant temperature sensor `entity_id` if you want that value to be used as the climate entity's current temperature; leave it blank to fall back to `26 C`.


## Feedback

If you run into problems, enable debug logging:

```yaml
logger:
  default: warning
  logs:
    custom_components.gree_central: debug
    custom_components.gree_central.climate: debug
```

## Protocol Probe

The repository includes a standalone, read-only diagnostic script. It discovers the
controller, negotiates the local AES session, reads the sub-device list, samples the
fields used by the integration, and probes additional status field names. It never
sends a `cmd` packet.

```powershell
python scripts/probe_gree_controller.py 192.168.50.172 -v
```

Use `--deep` to test candidate field names individually. The generated
`gree_probe_*.json` report contains raw envelopes and redacted decoded packets and is
ignored by Git.
