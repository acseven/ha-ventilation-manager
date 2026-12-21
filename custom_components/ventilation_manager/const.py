"""Constants: domain, subentry types and config keys."""

DOMAIN = "ventilation_manager"

# Subentry types. All but `wet_room` are single per entry.
SUB_WET_ROOM = "wet_room"
SUB_HOUSE = "house"
SUB_OUTSIDE = "outside"
SUB_SCHEDULE = "schedule"
SUB_BYPASS = "bypass"
SUB_OCCUPANCY = "occupancy"
SUB_CLIMATE = "climate"  # the split units (heating cap, shadow only)
SINGLE = frozenset({SUB_HOUSE, SUB_OUTSIDE, SUB_SCHEDULE, SUB_BYPASS, SUB_OCCUPANCY, SUB_CLIMATE})

# entry data (the unit; the climate entity is the entry's unique id)
CONF_CLIMATE = "climate_entity"
CONF_REMOTE = "remote_entity"
CONF_INDOOR_TEMP = "indoor_temp_sensor"
CONF_SILENCE = "silence_minutes"  # a repair issue after the unit is silent this long
CONF_SEND = "send_commands"  # off = shadow: decide and log, send nothing
# wet_room
CONF_ROOM = "room"
CONF_SENSOR = "humidity_sensor"
CONF_ON_ABOVE = "on_above"
CONF_OFF_BELOW = "off_below"
CONF_MAX_AGE = "max_age"  # minutes
# house
CONF_ROOMS = "room_sensors"
CONF_SLOW_ROOMS = "slow_room_sensors"
CONF_SLOW_MAX_AGE = "slow_max_age"  # minutes
CONF_MIN_ROOMS = "min_rooms"
CONF_START_DELTA = "start_delta"
CONF_HOLD_DELTA = "hold_delta"
CONF_CONFIRM = "confirm"  # minutes
# outside
CONF_OUT_RH = "outdoor_rh_sensor"
CONF_OUT_TEMP = "outdoor_temp_sensor"
CONF_WEATHER = "weather_entity"
CONF_WEATHER_MAX_AGE = "weather_max_age"  # minutes
# schedule (times "HH:MM:SS")
CONF_QUIET_START = "quiet_start"
CONF_QUIET_END = "quiet_end"
CONF_NIGHT_START = "peak_night_start"
CONF_NIGHT_END = "peak_night_end"
CONF_NIGHT_SPEED = "peak_night_speed"
CONF_BASE_SPEED = "base_speed"
# bypass (remote command names: no default, unused while commands are off)
CONF_BYPASS_POSITION = "bypass_position_sensor"
CONF_SETPOINT = "setpoint"  # °C
CONF_MARGIN = "margin"  # K
CONF_MIN_OUTDOOR = "min_outdoor"  # °C
CONF_OPEN_CMD = "open_command"
CONF_AUTO_CMD = "auto_command"
CONF_DAILY_RELEASE = "daily_release"
# occupancy (all optional)
CONF_AWAY_HELPER = "away_helper"  # input_boolean
CONF_PARTY_HELPER = "party_helper"  # input_boolean
CONF_ARRIVAL = "arrival_entity"  # input_datetime
CONF_TRAVEL_CAL = "travel_calendar"  # calendar
CONF_FAMILY_CAL = "family_calendar"  # calendar
CONF_PARTY_WORDS = "party_keywords"  # text, comma separated
CONF_TRACKERS_OWNTRACKS = "trackers_owntracks"  # device_tracker, many
CONF_TRACKERS_COMPANION = "trackers_companion"  # device_tracker, many
CONF_TRACKERS_OTHER = "trackers_other"  # device_tracker, many
CONF_TRACKER_AGE = "tracker_max_age"  # minutes
CONF_CO2 = "co2_sensor"  # sensor
CONF_CO2_MAX_AGE = "co2_max_age"  # minutes

# climate (all optional)
CONF_HVAC_UNITS = "hvac_units"  # climate, many
CONF_HVAC_POWER = "hvac_power_sensor"  # sensor, power
CONF_HVAC_CAP = "hvac_cap"  # °C

PLATFORMS = ["binary_sensor", "fan", "select", "sensor"]

# Control mode (the select entity). Only `auto` runs the engine.
MODE_AUTO = "auto"
MODE_MANUAL = "manual"
MODE_HOLIDAY = "holiday"
MODES = [MODE_AUTO, MODE_MANUAL, MODE_HOLIDAY]
