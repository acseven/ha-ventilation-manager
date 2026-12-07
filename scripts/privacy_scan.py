"""Privacy patterns (R18): no personal or local data in files, commits or PR text.

Shared by tests/test_privacy.py and .github/workflows/privacy.yml. Stdlib only.
Rules in docs/DEV-NOTES.md, section "Privacy".

    python3 scripts/privacy_scan.py               # scan the git-tracked files
    python3 scripts/privacy_scan.py --stdin NAME  # scan stdin, report it as NAME
    python3 scripts/privacy_scan.py --commits BASE HEAD  # messages and added lines of BASE..HEAD

A report gives the place and the pattern name only, never the matched text (CI logs are public).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
SKIP = {"uv.lock"}  # generated: hashes and URLs only
# Commits whose added lines were reviewed: test samples, no data (first 12 hex of the SHA).
REVIEWED_COMMITS = {
    "8e7f5eba3867": "first scanner: its own pattern text and fake samples",
}

# Synthetic test ids and HA actions; any other id of an HA domain is a hit.
ALLOWED_IDS = {
    "sensor.wet_room_1_humidity",
    "sensor.wc_rh",
    "sensor.kitchen_rh",
    "sensor.room_a_rh",
    "sensor.room_b_rh",
    "sensor.room_c_rh",
    "sensor.other_rh",
    "sensor.unit_temp_f",
    "sensor.unit_temp",
    "sensor.unit_out_temp",
    "binary_sensor.bypass",
    "climate.vent_unit_1",
    "climate.vent_unit_2",
    "climate.vent_unit_3",
    "climate.split_a",
    "climate.split_b",
    "sensor.hvac_power",
    "remote.vent_unit_1",
    "input_boolean.away_switch",
    "input_boolean.party_switch",
    "input_datetime.arrival_time",
    "calendar.travel_cal",
    "calendar.family_cal",
    "device_tracker.own_a",
    "device_tracker.comp_b",
    "device_tracker.other_c",
    "device_tracker.removed_c",
    "sensor.hall_co2",
    "weather.home_a",
    "climate.set_fan_mode",  # HA action
    "remote.send_command",  # HA action
    "fan.turn_on",  # HA action
    "fan.set_percentage",  # HA action
    "mobile_app_",  # the pattern text below
}
# Public hosts the repo links to; a subdomain of one is allowed too.
ALLOWED_URL_HOSTS = {
    "github.com",
    "githubusercontent.com",
    "home-assistant.io",
    "astral.sh",
    "pypi.org",
    "pythonhosted.org",
    "python.org",
    "claude.com",
    "anthropic.com",
    "example.com",
    "example.org",
    "hacs.xyz",  # README badges
    "shields.io",
}
# Code receivers and attribute names: `self.local`, `config.home`, `event.data`, `fan.state`.
_CODE_NAMES = {
    "self",
    "cls",
    "config",
    "entry",
    "hass",
    "threading",
    "os",
    "sys",
    "data",
    "options",
    "obj",
    "args",
    "kwargs",
    "result",
    "state",
    "event",
    "flow",
    "store",
    "runtime",
}
_ATTRS = {
    "attributes",
    "state",
    "data",
    "context",
    "domain",
    "entity_id",
    "name",
    "value",
    "last_updated",
    "last_changed",
    "last_reported",
    "now",
    "time",
    "today",
    "min",
    "max",
    "resolution",
    "fromisoformat",
    "event_type",
    "time_fired",
    "origin",
}

# Top-level modules of the homeassistant package: imports, not hosts.
_HA_MODULES = (
    "auth|backports|backup_restore|block_async_io|block_shared_serial|bootstrap|brands|"
    "components|config|config_entries|const|core|core_config|data_entry_flow|exceptions|"
    "generated|helpers|loader|requirements|runner|scripts|setup|util|io"  # io: public site
)
_HEX = "[0-9a-fA-F]"
_H4 = f"{_HEX}{{1,4}}"
# HA entity and helper domains (entity platforms, helpers, automations, zones).
_HA_DOMAINS = (
    "air_quality|alarm_control_panel|assist_satellite|automation|binary_sensor|button|calendar"
    "|camera|climate|conversation|counter|cover|date|datetime|device_tracker|event|fan"
    "|geo_location|group|humidifier|image|image_processing|input_[a-z]+|lawn_mower|light|lock"
    "|media_player|notify|number|person|remote|scene|schedule|script|select|sensor|siren|stt"
    "|sun|switch|tag|text|time|timer|todo|tts|update|vacuum|valve|wake_word|water_heater"
    "|weather|zone"
)
_FILE_EXT = "py|pyi|yaml|yml|json|md|txt|csv|toml|lock|cfg|ini|png|svg|html|js|sh"
# Dynamic DNS and remote-access suffixes.
_DDNS = (
    r"(?:ui\.)?nabu\.casa|duckdns\.org|ts\.net|no-ip\.(?:org|com|biz)|ddns\.net|dynu\.(?:com|net)"
    r"|freeddns\.org|myfritz\.net|synology\.me|dyndns\.org|hopto\.org|zapto\.org|sytes\.net"
    r"|mooo\.com|duckdns\.net|dedyn\.io|freemyip\.com"
)

_WRAP = r"(?:[ \t]*\r?\n\s*[\w-]+)*"  # a JWT segment can be wrapped at line ends
_LAT = r"[-+]?\d{1,2}\.\d"
_LON = r"[-+]?\d{1,3}\.\d"

PATTERNS: dict[str, re.Pattern[str]] = {
    # A dot after the address ends a sentence; a dot and a digit make a version (1.2.3.4.5).
    "ipv4": re.compile(
        r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)"
        r"(?!\w|\.\d)"
    ),
    # Full form, or compressed (::); not a slice (s[1::2]), a time (hh:mm:ss) or C++ (std::x).
    "ipv6": re.compile(
        rf"(?<![\w:\[])(?:(?:{_H4}:){{7}}{_H4}"
        rf"|{_H4}(?::{_H4}){{0,6}}::(?:{_H4}(?::{_H4}){{0,6}})?|::{_H4}(?::{_H4}){{0,6}})"
        r"(?![\w:\]])"
    ),
    # Not an address: a noreply domain, an image scale suffix (icon@2x.png) or a version pin.
    "email": re.compile(
        r"[\w.+-]{1,64}@(?!users\.noreply\.github\.com|anthropic\.com\b"
        r"|\d+x\.(?:png|jpe?g|webp|svg)(?![\w.-])|v?\d+(?:\.\d+)+(?![\w.-]))[\w-]+(?:\.[\w-]+)+"
    ),
    # Two floats with 4+ decimals in the lat/lon range; fewer decimals are plain numbers.
    "latlon": re.compile(rf"(?<![\w.])({_LAT}{{3,}})(?:\s*,\s*|\s+)({_LON}{{3,}})(?![\w.])"),
    "latlon_deg": re.compile(
        r"(?i)\b\d{1,2}\.\d{2,}\s*°?\s*[NS]\b[\s,]*\d{1,3}\.\d{2,}\s*°?\s*[EW]\b"
    ),
    "lat_or_lon": re.compile(
        r"\b(?:latitude|longitude|lat|lon|lng)[\"']?\s*[:=]\s*-?\d{1,3}\.\d{2,}"
    ),
    "jwt": re.compile(rf"eyJ[\w-]{{10,}}{_WRAP}(?:\s*\.\s*[\w-]+{_WRAP}){{2}}"),
    "github_token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*KEY-----"),
    # A literal value only: quoted, or a bare word with a digit or a symbol; not a variable,
    # a call, a placeholder (<x>, ${x}) or a mask.
    "secret": re.compile(
        r"(?i)(?<![a-z0-9])(?:api[_-]?key|password|passwd|token|client_secret|secret)"
        r"[\"']?\s*[:=]\s*(?:([\"'])[^\"'\s<>{}$*]{4,}\1"
        r"|(?=[^\s,;)]*[\d!@#%^&+/~-])[^\s\"'<>{}$*()\[\],;.]{4,}(?=[\s,;)]|$))"
    ),
    "local_path": re.compile(r"/(?:Users|Volumes|home)/[\w.-]|(?<![\w~/])~/[\w.-]"),
    # group 1: the label before the private suffix (checked against _CODE_NAMES).
    "hostname": re.compile(
        r"\b([\w-]{1,63})\.(?:lan|local|home|internal|localdomain|home\.arpa)\b(?![.-])"
        rf"|\b[\w-]{{1,63}}\.(?:{_DDNS})\b"
        rf"|\bhomeassistant\.(?!(?:{_HA_MODULES})\b)[a-z][\w-]*"
        r"|:"
        r"8123\b"  # HA port; split so this line is not a hit
    ),
    "url_host": re.compile(r"(?i)(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,15}://(?:[^\s/@]*@)?([\w.-]+)"),
    # group 1: the object id. Not a capital (an enum), async_, a file name or a call.
    "ha_id": re.compile(
        r"(?:notify\.)?mobile_app_[\w<>*]*"
        rf"|(?<![\w.])(?:{_HA_DOMAINS})\.(?!async_|(?:{_FILE_EXT})\b)([a-z0-9_<>*][\w<>*]*)"
        r"(?![\w(])"
    ),
    # RAMSES II device address: type:serial, NN:NNNNNN (hh:mm:ss does not match).
    "ramses_addr": re.compile(r"(?<![\w:])\d{2}:\d{6}(?![\w:])"),
    # HA device / config entry id: 32 hex digits (a git SHA has 40, a ULID is base32).
    "device_id": re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{32}(?![0-9a-fA-F])"),
}


def _allowed(name: str, m: re.Match[str], text: str) -> bool:
    """True for a match that is code, a placeholder or a public name, not data."""
    if name == "ha_id":
        return m.group(0) in ALLOWED_IDS or (m.group(1) or "") in _ATTRS
    if name == "hostname":
        return m.group(1) in _CODE_NAMES or text[m.end() : m.end() + 1] == "("
    if name == "url_host":
        host = m.group(1).lower().rstrip(".")
        return any(host == h or host.endswith("." + h) for h in ALLOWED_URL_HOSTS)
    if name == "latlon":
        return abs(float(m.group(1))) > 90 or abs(float(m.group(2))) > 180
    return False


def find(text: str) -> list[tuple[str, str, int]]:
    """(pattern name, match, line) for every hit that is not allowed."""
    hits = []
    for name, pattern in PATTERNS.items():
        for m in pattern.finditer(text):
            if not _allowed(name, m, text):
                hits.append((name, m.group(0), text.count("\n", 0, m.start()) + 1))
    return hits


def tracked() -> list[Path]:
    """Git-tracked files, except SKIP."""
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode()
    return [ROOT / p for p in out.split("\0") if p and p not in SKIP]


def scan_files() -> list[tuple[str, str, str, int]]:
    """(path, pattern name, match, line) for every tracked text file."""
    hits = []
    for path in tracked():
        try:
            text = path.read_text()
        except UnicodeDecodeError, FileNotFoundError:
            continue  # binary or deleted in the working tree
        hits += [(path.relative_to(ROOT).as_posix(), *h) for h in find(text)]
    return hits


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def _range(base: str, head: str) -> str:
    """base..head; head alone (its full history) when base is empty, zero or unknown.

    An unknown head raises: a failed git call must never pass as an empty scan.
    """
    _git("rev-parse", "--verify", "--quiet", f"{head}^{{commit}}")
    try:
        _git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
        return f"{base}..{head}" if base.strip("0") else head
    except subprocess.CalledProcessError:
        print(f"privacy: base {base!r} not found, scanning the full history", file=sys.stderr)
        return head


def commit_messages(base: str, head: str) -> str:
    """Messages of base..head (see _range)."""
    return _git("log", "--format=%B", _range(base, head))


def commit_diffs(base: str, head: str) -> list[tuple[str, str, str, int]]:
    """(commit:path, pattern name, match, line) for the added lines of each commit in range.

    A value added and removed again inside the range is still in history, so it is a hit.
    Line is the line number in the commit's diff output, not in the file.
    """
    out = _git(
        "log",
        "-p",
        "--no-color",
        "--format=commit %H",
        _range(base, head),
        "--",
        ".",
        *(f":!{p}" for p in SKIP),
    )
    hits, sha, path = [], "", ""
    for n, line in enumerate(out.splitlines(), 1):
        if line.startswith("commit "):
            sha = line[7:19]
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and sha not in REVIEWED_COMMITS:
            hits += [(f"{sha}:{path}", name, match, n) for name, match, _ in find(line[1:])]
    return hits


def main(argv: list[str]) -> int:
    if argv[:1] == ["--stdin"] and len(argv) == 2:
        hits = [(argv[1], *h) for h in find(sys.stdin.read())]
    elif argv[:1] == ["--commits"] and len(argv) == 3:
        try:
            text = commit_messages(argv[1], argv[2])
            diffs = commit_diffs(argv[1], argv[2])
        except subprocess.CalledProcessError as err:
            print(f"privacy: git failed, nothing scanned: {' '.join(err.cmd)}", file=sys.stderr)
            return 2
        hits = [("commits", *h) for h in find(text)] + diffs
    elif not argv:
        hits = scan_files()
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for place, name, _, line in hits:
        print(f"{place}:{line}: {name}")  # never the match itself
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
