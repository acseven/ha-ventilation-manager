# Ventilation Manager

Humidity-led fan speed for a heat-recovery ventilation unit in Home Assistant. A control layer on
top of [`ramses_cc`](https://github.com/ramses-rf/ramses_cc): one decision engine with explicit
priorities picks the speed and records the reason for each change.

[![License](https://img.shields.io/github/license/acseven/ha-ventilation-manager)](LICENSE)
[![Validate](https://github.com/acseven/ha-ventilation-manager/actions/workflows/validate.yml/badge.svg)](https://github.com/acseven/ha-ventilation-manager/actions/workflows/validate.yml)

> [!WARNING]
> **Shadow by default.** The unit option "Send commands to the unit" is off after install: the
> integration reads the unit and the sensors, decides, and shows what it would send ("would send
> medium: …"). Switch it on to control the unit (see [docs/cutover.md](docs/cutover.md)).
> Entities, actions and stored data can change without notice.

## What it does

- **Wet-room peaks**: when a WC or kitchen gets wetter than the house baseline by a set margin,
  a boost starts at once (high by day, medium at night, capped at 2 h).
- **House humidity**: a boost starts when, for 30 min, the house mean RH is high (on above 72 %,
  off below 67 %) and the inside air is wetter than the outside air by more than 2.0 g/m³
  (absolute humidity). It holds while Δ > 0.7 g/m³, and stops after 15 min below 67 %.
  Quiet hours (default 22:00-07:00) block it, except while away; wet-room peaks still run.
- **Outside air**: the unit's own outdoor sensors first, a weather entity as fallback.
- **Stale inputs**: each input has a max age. A decision that needs a missing or stale input is
  held, never guessed.
- **One reason**: a sensor names the branch and the values behind the current speed, and the
  last 100 decisions are kept.

Priorities, highest first: manual hold, safety (defrost / fault from the unit), wet-room peak,
house humidity, schedule, base speed.

## Screenshots

<!-- Screenshots: made-up data only. Route to be chosen by the maintainer. -->
_Screenshots will follow: the device page, the reason sensor and the configuration flow._

## Installation

Requires Home Assistant **2026.11** or newer and a ventilation unit set up with
[`ramses_cc`](https://github.com/ramses-rf/ramses_cc) (its `climate` entity and its `remote` entity).

### Marketplace (add from link)

The Marketplace is built into Home Assistant 2026.11 and newer (it replaces HACS). Adding a
repository from a link needs a GitHub connection in the Marketplace.

1. Go to **Settings** > **Marketplace**.
2. In the upper-right corner, select **Add from link**.
3. Under **GitHub link**, enter `acseven/ha-ventilation-manager`, then select **Add**. If asked,
   select the integration type under **Type**, then select **Add** again.
4. Select **Ventilation Manager** in the list, select **Install**, then **Install** again.
5. Restart Home Assistant if a repair asks for it (**Settings** > **System** > **Repairs**).

### Manual

1. Download the repository (or the latest release, once one exists).
2. Copy `custom_components/ventilation_manager` into the `custom_components` folder of your
   Home Assistant configuration.
3. Restart Home Assistant.

## Configuration

1. **Settings > Devices & services > Add integration**, then search for
   **Ventilation Manager**.
2. Pick the unit's `climate` entity, its `remote` entity and an indoor temperature sensor. One
   entry per unit.
3. On the integration page, add the parts:
   - **Wet room** (one per room): humidity sensor, peak start and clear levels;
   - **House**: room humidity sensors, slow sensors, rooms needed for the mean, start and hold Δ,
     confirmation time;
   - **Outside**: the unit's outdoor humidity and temperature, a weather fallback;
   - **Schedule**: quiet hours, the night peak window and the peak speed at night;
   - **Bypass**: the bypass position sensor, free-cooling set point and margin, the remote command names;
   - **Occupancy**: away and party switches, an arrival time helper, travel and family calendars with party words, presence trackers, and a CO2 sensor. All fields are optional. The calendars and trackers only matter in shadow review until a founder-approved binding.

The entry stays idle until it has a **House** part with enough rooms. Every value can be changed
later with **Reconfigure**; the entry reloads.

## Entities

| Entity | What it shows |
| --- | --- |
| Unit speed (`fan`) | The unit's current speed as a preset (low, medium, high, boost). Read only. |
| Control mode (`select`) | Auto, Manual or Holiday. |
| Reason (`sensor`) | Why the current speed was chosen, with the values. |
| House humid (`binary_sensor`) | The house humidity branch is on. |
| Humidity peak (`binary_sensor`) | One per wet room: a peak is running. |

## Modes

| Mode | Behaviour |
| --- | --- |
| **Auto** | The engine runs at the normal base speed and schedule. |
| **Manual** | The engine pauses: no decision, the unit keeps what you set. |
| **Holiday** | The engine runs at a low base speed with no schedule slots. Peaks, house boost and safety still run. |

## Actions

| Action | What it does |
| --- | --- |
| `ventilation_manager.set_manual` | Holds the automatic decisions for a number of minutes. |
| `ventilation_manager.clear_manual` | Ends the hold now. |
| `ventilation_manager.get_decisions` | Returns the recent decisions (response only). |

## Repairs

**The ventilation unit is silent**: raised when the unit has not reported for longer than the
configured time (default 120 min). Decisions are held meanwhile. The issue clears itself when
the unit reports again.

## Limits

- Commands go to the unit only while "Send commands to the unit" is on (see the warning above).
- Reads the `ramses_cc` `fan_mode` text "speed 1, low" … "speed 3, high"; other units are untested.
- Diagnostics replace every entity id and room name with a placeholder.

## Languages

English and Portuguese.

## Development

Python 3.14 with [uv](https://docs.astral.sh/uv/). The gate:

```sh
uv sync --python 3.14
uv run --python 3.14 pytest -q
uv run ruff check .
```

The engine (`custom_components/ventilation_manager/engine/`) is pure Python with no Home
Assistant imports. Rules: [docs/DEV-NOTES.md](docs/DEV-NOTES.md).

## References

- [`ramses_cc`](https://github.com/ramses-rf/ramses_cc): the Home Assistant integration for
  RAMSES-II RF systems. It provides the unit's `climate` and `remote` entities.
- [`ramses_rf`](https://github.com/ramses-rf/ramses_rf): the Python library for the RAMSES-II RF
  protocol that `ramses_cc` is built on.

## License

[MIT](LICENSE)
