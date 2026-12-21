# Dev notes: Ventilation Manager (`ventilation_manager`)

Target: Home Assistant **2026.11**, distributed as a custom integration through the built-in
**Marketplace** (HACS was folded into HA in 2026.11; it still reads `hacs.json`).

Developer docs: **contributors.home-assistant.io** (`/core/...`, `/marketplace/...`, `/blog/...`).

What it is: a control layer on top of `ramses_cc`, not a replacement. It reads humidity,
temperature and unit state, decides one fan speed with explicit priorities, and sends it to the
unit through the unit's `climate` entity (`climate.set_fan_mode`) and, where needed,
`remote.send_command`.

## Rules we follow

### Manifest and Marketplace
Planned keys:
- `manifest.json`: `domain: "ventilation_manager"`, `name: "Ventilation Manager"`, `codeowners`,
  `documentation`, `issue_tracker`, `version` (SemVer, = release tag), `config_flow: true`,
  `iot_class: "calculated"`, `integration_type: "service"`, `dependencies: []`,
  `after_dependencies: ["ramses_cc"]` (soft: the unit entities load first when present; the
  engine reads no history, so no `recorder`), `requirements: []`. Check the 2026.10
  `categories` list for a fitting value (climate / ventilation).
- `hacs.json`: `{"name": "Ventilation Manager", "homeassistant": "2026.11.0"}`.
- Brand: `custom_components/ventilation_manager/brand/icon.png` (local images, no brands-repo PR).

### Translations
- Ship **`translations/en.json` (complete) + `translations/pt.json`**. No `strings.json`.
- `[%key:common::…%]` references are NOT resolved for custom integrations: write the text out.

### Config entry and subentries
- One config entry per ventilation unit. The unit lives in the **entry data** (user step and
  entry `async_step_reconfigure`): the `climate` entity (= the entry unique id; reconfigure
  changes both in one update, aborts `already_configured` if another entry has it), the remote
  entity that holds the commands, the indoor temperature sensor. Subentry types
  (`async_get_supported_subentry_types`):
  - `wet_room`: one per room (WC, kitchen): humidity sensor, peak threshold, peak duration;
  - `house`: room humidity sensors (and their max age: room sensors only, the unit inputs keep
    the engine defaults), slow sensors, `min_rooms`, start / hold Δ, confirmation time;
  - `outside`: outdoor temperature and RH. Primary: the unit's own outdoor sensors. Fallback: a
    weather source, used while the primary is unknown / unavailable (it goes unknown after each
    `ramses_cc` reload). Confirmation delay for "outside air drier";
  - `schedule`: night, 11h slowdown, bypass windows, quiet hours (default 22:00-07:00),
    base speed (low / medium / high, default medium).
  - `climate` (R23 K-2, all optional, shadow only): split-unit `climate` entities, the HVAC power
    sensor, the heating cap (default 24 °C). The controller reads them into the K-1 engine
    (`engine/hvac.py`) on each update and shows one enum sensor per unit (over / within the cap /
    hold). It never calls a climate service. No units bound: no work, no entities.
- Subentries that own entities get their **own device** (`DeviceEntryType.SERVICE`; one device =
  one entry and at most one subentry since 2026.7). Add entities with
  `async_add_entities(..., config_subentry_id=…)`.
- Subentry add/edit/remove does not reload the entry: use **one update listener** that reloads.
  Reconfigure via `_get_reconfigure_subentry()` + `async_update_and_abort`, plain `OptionsFlow`.
  **Never** combine the listener with `async_update_reload_and_abort` or `OptionsFlowWithReload`
  (subentry and options: `ValueError` in 2026.11; config-flow reload helpers and
  `_abort_if_unique_id_configured(updates=…)`: error from 2026.12, pass `reload_on_update=False`).

### Runtime data and setup
- `entry.runtime_data` typed (`type VentConfigEntry = ConfigEntry[VentRuntime]`), set before
  `async_forward_entry_setups`. No `hass.data`.
- Setup/unload raise `ConfigEntryError` / `ConfigEntryNotReady` on failure. They return `True`:
  2026.11 prefers `None` but still accepts a boolean from a custom integration, and the 2026.10
  test pin needs it. Cleanup via `entry.async_on_unload`. `async_unload_platforms_or_raise` is
  2026.11-only: with the 2026.10 pin, use `async_unload_platforms`.
- Setup builds the engine `Config` from the entry data and subentries (`entry_config.build`, no
  HA imports) and runs `Config.check_rooms`. Incomplete (no `house` yet, fewer rooms than
  `min_rooms`): setup succeeds idle (`runtime_data.config is None`), logs one warning; the
  listener is registered first, so adding rooms reloads it. A config the engine cannot run
  (repeated room or sensor, `Config` errors) is a `ConfigEntryError`.
- Every subentry form runs the same `build` on the entry plus the candidate and shows a
  `ValueError` as `invalid_config` (`{error}`). "Too few rooms" is an error on the `house` form
  only; no `house` yet is never a form error.

### Controller (`runtime.py`)
- One `Controller` per loaded entry: reads the bound entities (`last_reported` is the seen time,
  `unavailable` / non-numeric is `None`), runs `decide()` on each state change of a bound entity
  and on a 1-min timer, notifies the entities.
- Tracker freshness: OwnTracks uses its fix time (`update_timestamp`). Other trackers have no
  report-time attribute, and a restart sets `last_reported` to the start time, so the first
  `last_reported` seen after load is a baseline only; a later one is a report. An
  `unavailable` / `unknown` write is no report: the baseline is taken again on the next real
  state. The last report time is saved (`tracker_seen`); none saved means unknown (stale).
  An unknown tracker blocks a presence away from starting, and it also ends a running presence
  away and clears its 6 h clock (helper and calendar away are not affected). So on the first
  start with a store that has no `tracker_seen`, a running presence away ends.
- The unit speed is the climate entity's `fan_mode` text (`engine.backtest.parse_speed`):
  "speed 1, low" / "speed 2, medium" / "speed 3, high"; "speed 3 temporary override" is a timer
  boost (BOOST, read as a manual change: the engine never sends BOOST). A gap (None) is not a
  speed change, nor is the first reading after a restart. Default max age 60 min (gap
  median 10, p90 36, p95 50 min). Temperatures are converted from `unit_of_measurement`.
- **Commands only when switched on.** Commands go out only when the entry's `send_commands`
  (unit form, default off) is on; off is shadow. `Controller._send` is the only command path
  (`ramses_cc.send_command` on the remote entity, command `low` / `medium` / `high`).
  While it is off, the command fields of `State` (`last_command`, `last_command_at`,
  `prev_command`) keep their old values, so the engine never believes it sent. The reason
  sensor shows "would send X: …".
- The `Store` (`ventilation_manager.<entry_id>`) holds the engine `State` (`storage.py`, JSON) and
  the control mode and `saved_at`; delayed save, flushed on unload, deleted with the entry. A
  store that does not decode is logged and replaced by a fresh `State`. Only `auto` runs the
  engine at its normal base. `holiday` runs it with a low base speed and no schedule slots (peaks,
  house boost and safety still run; the reason starts with "holiday:"). `manual` pauses it; leaving `manual`
  clears the "since" timers.
- Upgrade from 4a: a store saved with mode `holiday` (then a pause) now runs at LOW.
- Unit silence: when the climate entity has not reported (or stays unavailable / unknown) for
  `silence_minutes` (unit form, default 120: the p99 gap is 110 min), a repair issue
  `unit_silent_<entry_id>` (warning, not fixable) is raised. It clears itself on the next
  report, and is deleted with the entry. The engine already holds on a stale unit reading.
  The issue is also deleted when the entry unloads (reload, disable). After a restart or a
  reload the silence window starts again from that moment (no store field): a unit that was
  silent gets the issue again only after a full window. The engine's 60-min stale hold
  still covers safety.
- Decision log: one entry per change of (speed, target, priority, unit speed), the last 100,
  in the store; the reason is kept as data (it has live numbers). `agree`: target == unit
  speed (None if one is unknown).
- Shadow mode: commands go out only when the entry's `send_commands` (unit form, default off)
  is on; off is shadow. Each minute tick counts agree / disagree in
  `shadow` (store), when both the target and a fresh unit speed (within the unit max age)
  are known; `agree` in the log uses the same fresh speed. The counts are saved every 10
  counted minutes: HA stop does not unload the entry, so a restart loses up to 10 minutes
  (a reload saves on stop). Diagnostics
  `shadow`: since, minutes, agreement rate, last 10 disagreements from the log. `_send`
  also refuses an unavailable unit or a unit report older than the unit max age (60 min).
  Actions: `set_manual` (minutes; sets `State.manual_until`, the engine holds), `clear_manual`,
  `get_decisions` (response only). They need a loaded, configured entry.
- Diagnostics: entry and subentry data, mode, decision, state, log. Every entity id in the config
  becomes `entity_N` and every wet-room name / key `room_N`, also inside the reason text; the
  entry title is redacted.
- The "since" timers (`house_above_since`, `house_high_since`, `house_high_off_since`,
  `peak_off_since`) only count while the engine runs: they are cleared on a return to `auto`
  and on a restore older than `max_age`, so a confirm or debounce restarts.

### Devices
- `DeviceInfo` is a **dataclass** (2026.11): kwargs only, no dict access, no `via_device`
  (use `via_device_id`).
- Never attach our entities to the `ramses_cc` unit device. Optional link via `via_device_id`
  resolved with `async_entity_id_to_device`.

### Entities
- `has_entity_name=True`, `translation_key`, unique_id `f"{subentry_id}_{key}"` (or
  `f"{entry_id}_{key}"` for entry-level entities).
- Planned platforms: `select` (control mode: auto / manual / holiday), `fan` (speeds on the device
  page), `sensor` (reason for the current speed, `device_class=ENUM` with `options`),
  `binary_sensor` (wet-room peaks, house humid), diagnostic entities with
  `EntityCategory.DIAGNOSTIC`.
- Big attributes (decision log) in `_unrecorded_attributes`.
- Tracking: `async_track_state_change_event` in `async_added_to_hass` + `async_on_remove`;
  `new_state` may be `None`.
- **Stale and unavailable inputs.** The unit is heard with radio gaps of 10-25 min and `ramses_cc`
  marks its entities `unavailable` after 15 min of silence. The engine receives `None` for an
  unavailable or unknown input, and each input carries its last-seen time. Rule: **never send a
  command on stale state**; a decision that needs a missing input is held, not guessed.
  Each input has its own max age, fitted to its cadence (`room_max_age`, `input_max_age`).
  The house mean needs `min_rooms` fresh rooms. When the set of rooms in the mean changes, no
  house boost starts for `set_settle`; on the house-mean baseline the wet rooms that did not join
  or leave neither latch on nor start in that time (a room that joined or left keeps its own
  decision). Running boosts, their end debounce and the time steps go on.

### Persistence
- `helpers.storage.Store(hass, VERSION, f"{DOMAIN}.{entry_id}", minor_version=…)`,
  `async_delay_save`, migrations via `_async_migrate_func`.
- Persist what must survive a restart: boost start time and kind, last speed change and its
  source, manual-lock expiry, last N decisions.
- `RestoreEntity` / `async_get_last_extra_data` where an entity needs its own state back
  (no `RestoreStateData.last_states`, removed 2026.11).

### Actions
- Registered in **`async_setup`** (`services.py`, `CONFIG_SCHEMA =
  cv.config_entry_only_config_schema(DOMAIN)`); field `config_entry_id` resolved with
  `service.async_get_config_entry`.
- Candidates: `set_manual` (speed + duration), `clear_manual`, `get_decisions`
  (`SupportsResponse.ONLY`).
- Errors: `ServiceValidationError` / `HomeAssistantError` with translation keys.
  `services.yaml` + `icons.json`.

### Repairs
- `ir.async_create_issue(..., config_entry_id=)` (auto-removed with the entry). No
  `config_subentry_id` parameter. Only `is_persistent=True` issues are restored after a restart:
  rebuild the others at setup.
- Candidates: unit silent for too long; a configured sensor missing; gateway watchdog (scope is open).

### Diagnostics
- `diagnostics.py` with `async_redact_data`: redact entity ids, device ids and any radio address.
  Include engine config, last decisions and input freshness. `system_health.py` optional.

### Tests
- `pytest-homeassistant-custom-component==0.13.375` (pins HA 2026.10.4, needs Python
  ≥ 3.14.2): no release pins HA 2026.11 yet, and 0.13.375 does not run on 2026.11. Bump to the
  first 2026.11 release when it appears. Until then the tests cannot catch 2026.11-only rules.
  Dev tools are pinned in `pyproject.toml` (`[dependency-groups] dev`) and locked in `uv.lock`.
  Gate: `uv run --python 3.14 pytest -q` and `uv run ruff check .`.
- HA tests live in `tests/ha/` (`enable_custom_integrations` there), `asyncio_mode = "auto"`,
  `freezer`. Entity ids in tests are made up.
- Engine tests need no HA. Backtests replay synthetic history fixtures through the engine.

## Architecture
- `engine/`: pure Python, **no HA imports**. Inputs are plain values plus timestamps; output is a
  decision (target speed, reason, priority, hold time) or "no command".
  Priorities, highest first:
  1. manual (locks for N min);
  2. safety (defrost / fault reported by the unit);
  3. wet-room peak boost (immediate; high, max 2 h; medium 22:00-08:00);
  4. house humidity on absolute-humidity hysteresis (start Δ > 2.0 g/m³ for 30 min, hold while
     Δ > 0.7); quiet hours (default 22:00-07:00) block start and hold, but not wet-room peaks
     and not while away (R30);
  5. schedule (night / day, 11h slowdown, bypass);
  6. base speed (schedule subentry, default medium); peak, house boost, pre-purge and
     arrival purge never run below it; away, party and holiday keep their own speeds.
  One source decides the speed. Each change records its reason.
- Humidity is compared in **absolute** terms (g/m³), computed in the engine from RH and
  temperature (Magnus formula, stdlib only). Δ = inside − outside. House boost: START when
  Δ > 2.0 g/m³ for 30 min, HOLD while Δ > 0.7, STOP at Δ ≤ 0.7 (all configurable). Reasons name
  the branch and give the values and the outdoor source, for example
  `hold: Δ 1.8 g/m³ > 0.7 (outside 10.8 < inside 12.6)`.
- A switch of the outdoor source (unit ↔ weather) never starts or stops a boost by itself.
- HA layer: binds the engine to config subentries, state tracking, entities, storage and the
  command sender. A shadow mode runs the engine and logs decisions without sending commands.

## Backtest
- `python -m custom_components.ventilation_manager.engine.backtest HISTORY_DIR` replays a folder
  of `time_utc,value` CSVs (one file per signal, names in `DEFAULT_MAP` / `LIVE_MAP`) through
  the engine, one step per minute, and prints a Markdown report: minutes per speed (engine vs
  history), boosts, manual holds, stale inputs, disagreements, parity with the live helper
  binaries, the house-branch skips by cause, and agree / differ / held per local day.
- Options: `--baseline dry` (dry-zone baseline; starts at the first dry-zone row),
  `--max-age-min N`, `--step-min N`, `--follow` (assume the unit obeys the engine; without it,
  every speed change in the history looks external), `--no-days`, `--out FILE`.
- `seen` is the time of the last row, so the history gaps act as real staleness. A history of
  state changes only can make a signal look older than it is live.
- Real history is private: keep it and its reports outside the repo. Tests use the synthetic
  folder `tests/fixtures/history/`.

## Privacy
- No personal data in the repo: no names, emails, addresses, real entity ids, device ids,
  hostnames, IPs, tokens or radio (RAMSES) addresses — in code, tests, fixtures, docs, commits or
  PRs.
- Fixtures hold synthetic values and times only (humidity, temperature, speed, timestamps);
  entity ids in fixtures are synthetic (for example `sensor.wet_room_1_humidity`).
- Diagnostics redact identifiers.
- Guard: `scripts/privacy_scan.py` (stdlib), run by `tests/test_privacy.py` and the CI job
  `scan` (`.github/workflows/privacy.yml`) on files, commit messages and PR title/body. A new
  synthetic entity id goes on `ALLOWED_IDS`. Fixture times stay on whole minutes.
