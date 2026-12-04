# Cut-over and rollback

From shadow (decide and log only) to active (send commands), and back.

## Cut-over
1. Install the release; check that the reason sensor still updates (still shadow).
2. Disable the old ventilation automations (for example a night speed schedule and a humidity
   boost), so only one controller drives the unit.
3. Reconfigure the unit and switch on "Send commands to the unit".
4. Check within 10 min: the unit speed follows the decision; the HA log has no errors from the
   integration.

Do it by day, so the first night is watched from its start.

## Rollback (no new release)
1. Reconfigure the unit and switch off "Send commands to the unit": shadow again at once.
2. Enable the old ventilation automations again.
3. If the integration itself fails: also install the previous release.

## Night and scope
- No high speed at night by default: wet-room peaks run at `peak_night_speed` (medium) in the
  peak night window, and the house boost is blocked in quiet hours (not while away, R30). A manual change by a person
  is respected for the override time.
- The integration controls only the ventilation unit (fan speed, bypass), never heating or
  cooling.

## Watch in the first days
- Night: no high speed in the night window (unit speed history).
- Commands per day and flapping (more than 1 change per 15 min).
- Unit speed vs decision: mismatches (manual override, unit not following).
- Wet-room peaks end within the boost time; house mean RH vs the house high on/off values.
- Bypass commands, if the bypass subentry is configured.
- HA repairs: "unit silent", and holds on stale inputs.
