# Home Assistant Gree Central Climate

[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Marketplace Custom](https://img.shields.io/badge/Marketplace-Custom-yellow.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Maintainer](https://img.shields.io/badge/maintainer-%40myhades-green)](https://github.com/myhades)
[![Release](https://img.shields.io/github/v/release/myhades/ha-gree-central-climate)](https://github.com/myhades/ha-gree-central-climate/releases)

A Home Assistant integration for controlling Gree central air conditioning systems locally.

## Installation

Home Assistant Core must be `2026.12.0` or newer.

### Method 1: Through Marketplace

This repository is not in the default list yet. To add it, navigate to "Settings" > "Marketplace" > "Add from link" and enter `https://github.com/myhades/ha-gree-central-climate` or use the My button below.

Then, navigate to "Settings" > "Marketplace" > "Gree Central Climate" and install the integration.

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=myhades&repository=ha-gree-central-climate&category=integration)

### Method 2: Manually

Download the repo and copy the folder `/custom_components/gree_central` into your Home Assistant's `/config/custom_components` directory. Then, reboot Home Assistant.

## Configuration

Use the controller's IPv4 address as the host address.

To add the integration, navigate to "Settings" > "Devices & services" > "Add integration" > "Gree Central Climate" or use the My button below. Then, follow the config flow.

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=gree_central)

## Options

Navigate to "Settings" > "Devices & services" > "Gree Central Climate" > "Configure".

To change the controller IP address, open the integration entry's menu and choose
"Reconfigure". The new address must belong to the same controller; existing entity
IDs, names, and options are preserved.

The indoor-unit list is refreshed every five minutes. Newly discovered units are
added automatically without reloading the integration.

### Fake Server

Fill in "Fake server IP address" with the IP address of your Home Assistant host to enable the local fake server. Leave it blank to disable it. If enabled, you must add a local DNS record which points `dis.gree.com` to that same IP.

### Temperature Reading

Each indoor unit has its own temperature entity picker in options, labeled with
the unit's Home Assistant device name. Select a temperature sensor to use its
reading as the climate entity's current temperature. Leaving the field empty, or
an unavailable sensor, falls back to `26 C`.

The integration uses Celsius internally. Home Assistant converts temperatures for
users who select Fahrenheit, including temperature control commands.

## Feedback

To report an issue, please include details about your controller and indoor units, along with diagnostics and debug logs of this integration.

Use "Download diagnostics" in the integration entry's menu to export cached
controller metadata and indoor-unit states. Addresses, device names, sensor entity
IDs, and encryption keys are excluded or redacted. Downloading diagnostics does
not send requests to the controller.

You can enable debug logging in the UI (if possible) or add the following to your Home Assistant configuration:

```yaml
logger:
  default: warning
  logs:
    custom_components.gree_central: debug
```

Normal polling does not produce integration INFO messages. Indoor units log one
WARNING after two consecutive status timeouts and one INFO when communication
recovers. DEBUG includes timeout counters, connection stages, transport changes,
and command acknowledgements with the subsequent reported state. A command
acknowledgement alone does not mean the requested settings were applied.

Malformed packets are logged as metadata only, without raw or decrypted payloads
or session keys. Logs still include network addresses, indoor-unit identifiers,
and requested settings; review them before sharing publicly. The standalone
probe's `--verbose` output is separate from Home Assistant's DEBUG logging.

## Protocol Probe

The standalone, read-only diagnostic script needs the `cryptography` package
(`python -m pip install cryptography` outside Home Assistant). It discovers the
controller, negotiates the local AES session, reads the sub-device list, samples the
fields used by the integration, and probes additional status field names. It never
sends a `cmd` packet.

```powershell
python scripts/probe_gree_controller.py 192.168.50.172 -v
```

Use `--deep` to test candidate field names individually. The generated
`gree_probe_*.json` report contains raw envelopes and redacted decoded packets and is
ignored by Git.

## Commits and releases

Use short English commit subjects in the form `type: description`. Describe one
change per commit with an imperative verb, e.g. `fix: ignore stale controller replies`.
Optional scopes such as `feat(climate): add a fan mode` are supported. Keep the
individual commits when merging a branch with multiple changes.

The Release workflow reads non-merge commits since the latest published stable
release, oldest first. It keeps the original subjects under **New** (`feat`),
**Fixes** (`fix`) and **Maintenance** (all other types, including `build`, `ci`,
`chore`, `docs` and `test`). It skips empty sections and the target version bump.
The notes start with the minimum HA version when increased,
and end with a **Full Changelog** comparison link.

1. Change `custom_components/gree_central/manifest.json` in a separate commit named
   `build: bump integration version to 0.4.1`, substituting the desired version.
2. Preview locally with `python .github/scripts/release_notes.py v0.4.0 0.4.1`
   using the previous release tag and the new version without a leading `v`.
   The command reads committed history through `HEAD` and needs the previous tag.
3. Merge into `main`. In "Actions" > "Release" > "Run workflow", enter the version
   and leave `publish` unchecked to review the summary without creating a tag.
4. Run the workflow again on `main` with `publish` checked. It verifies the
   manifest and runs **Tests** against the minimum and stable HA
   versions. It creates the tag and GitHub Release at the validated commit only
   if the branch has not advanced and the tag is still unused.

The Tests workflow also runs on pull requests to `main` and can be dispatched
independently. The checks use simulated controller replies and need no hardware.

## Thanks

Thanks to [xcy1231](https://github.com/xcy1231) for the original [`gree2` project](https://github.com/xcy1231/Ha-GreeCentralClimate).
